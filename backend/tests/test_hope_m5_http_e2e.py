from __future__ import annotations

from datetime import datetime
import csv as csv_parser
from io import BytesIO, StringIO

from PIL import Image
from app.wechat_pay import PayResult, WeChatPayError

from fastapi.testclient import TestClient

from app.hope.config import AFTER_SALES_TERMS_VERSION
from app.hope.ai_guide import MockAIGuideProvider
from app.hope.clock import BJ_TZ, Clock
from app.hope.router import create_hope_app
from app.hope.sms import MockSmsProvider
from app.hope.worker import run_worker_cycle
from tests.pg_test_helper import historical_order, isolated_test_schema, make_test_hope_settings


def _enter(client: TestClient, path: str, openid: str) -> dict:
    sep = "&" if "?" in path else "?"
    r = client.get(f"{path}{sep}mock_openid={openid}")
    assert r.status_code == 200
    assert "no-store" in r.headers.get("cache-control", "")
    s = client.get("/api/hope/session")
    assert s.status_code == 200
    return s.json()


def _csrf(sess: dict) -> dict[str, str]:
    return {"X-Hope-CSRF": sess["csrf"]}


def test_prepay_records_only_allowlisted_provider_code(monkeypatch):
    with isolated_test_schema() as dsn:
        clock = Clock(datetime(2026, 12, 24, 21, 30, tzinfo=BJ_TZ))
        cfg = make_test_hope_settings(dsn)
        app = create_hope_app(cfg, clock=clock)
        with TestClient(app, base_url=cfg.public_base_url) as buyer:
            sess = _enter(buyer, "/h5", "wx_prepay_fixture")

            def unavailable(**_):
                raise WeChatPayError("synthetic provider-only detail", status_code=503,
                                     raw_body='{"code":"SYSTEM_ERROR","message":"synthetic provider-only detail"}')

            with monkeypatch.context() as patch:
                patch.setattr(app.state.hope_pay_gw, "create_miniprogram_payment", unavailable)
                result = buyer.post("/api/hope/orders", headers=_csrf(sess), json={
                    "quote_day":"2026-12-24","seat_count":2,"unlock_date":"2027-12-24",
                    "checkout_intent":"ci_provider_fixture","terms_version":AFTER_SALES_TERMS_VERSION,
                    "return_entry_saved": True, "agreed_after_sales":True,
                })
            assert result.status_code == 502
            assert result.json() == {"detail":"暂未能发起微信支付，请先查看我的订单"}
            with app.state.hope_pg.transaction("api") as conn:
                row = conn.execute("SELECT pay_status,prepay_error FROM orders WHERE checkout_intent=%s",
                                   ("ci_provider_fixture",)).fetchone()
            assert row == {"pay_status":"UNPAID","prepay_error":"SYSTEM_ERROR"}


def test_full_hope_v1_http_e2e_lifecycle(monkeypatch):
    """
    Full HTTP end-to-end verification across separate WeChat browser clients:
    Admin -> Vendor private activation -> Buyer scans QR -> Pays ¥15 (3 seats) ->
    Fixed ¥3 split executes -> Buyer uses AI & seals -> Seat 2 async self-write + mutual notes ->
    Seat 3 gifted wish delayed 1 year -> Free blessing -> Next-year unlock (delete chat / new browser) ->
    Revisit question -> Side-by-side compare -> Outcome -> Vendor dashboard -> Admin reconciliation.
    """
    start = datetime(2026, 12, 24, 21, 30, 0, tzinfo=BJ_TZ)
    with isolated_test_schema() as dsn:
        clock = Clock(start)
        cfg = make_test_hope_settings(dsn)
        sms_prov = MockSmsProvider()
        ai_prov = MockAIGuideProvider()
        app = create_hope_app(cfg, clock=clock, ai_provider=ai_prov, sms_provider=sms_prov)

        with (
            TestClient(app, base_url=cfg.public_base_url) as admin_c,
            TestClient(app, base_url=cfg.public_base_url) as other_admin,
            TestClient(app, base_url=cfg.public_base_url) as vendor_c,
            TestClient(app, base_url=cfg.public_base_url) as xiaolin_c,
            TestClient(app, base_url=cfg.public_base_url) as aning_c,
            TestClient(app, base_url=cfg.public_base_url) as sister_c,
            TestClient(app, base_url=cfg.public_base_url) as friend_c,
            TestClient(app, base_url=cfg.public_base_url) as stranger_c,
        ):
            # Health & static H5 SPA assets
            assert admin_c.get("/healthz").json()["ok"] is True
            assert admin_c.get("/h5/static/styles.css").status_code == 200
            assert admin_c.get("/h5/static/app.js").status_code == 200

            # 1) Admin logs in & generates promo batch (public QR + separate private activation link)
            tok = admin_c.post("/api/hope/admin/login", headers={"Origin": cfg.public_base_url}, json={"password": cfg.admin_password}).json()["csrf_token"]
            admin_h = {"Origin": cfg.public_base_url, "X-CSRF-Token": tok}
            batch = admin_c.post(
                "/api/hope/admin/promo-batches",
                headers=admin_h,
                json={"batch_name": "NY26", "prefix": "NY", "count": 2},
            ).json()["items"]
            promo_code = batch[0]["code"]
            act_token = batch[0]["activation_token"]

            # Public /q/{code} BEFORE vendor activation CANNOT activate and CANNOT silently downgrade to organic!
            bad_scan = _enter(xiaolin_c, f"/q/{promo_code}", "wx_xiaolin")
            assert bad_scan["has_promo_entitlement"] is False
            assert bad_scan["promo_error"]
            r_bad_ord = xiaolin_c.post(
                "/api/hope/orders",
                headers=_csrf(bad_scan),
                json={"quote_day": clock.now_utc().astimezone(BJ_TZ).date().isoformat(), "seat_count": 3, "unlock_date": "2027-12-24", "checkout_intent": "ci_blocked", "terms_version":AFTER_SALES_TERMS_VERSION, "return_entry_saved": True, "agreed_after_sales": True},
            )
            assert r_bad_ord.status_code == 400

            # 2) Vendor activates via PRIVATE activation URL
            v_sess = _enter(vendor_c, f"/h5/vendor/activate/{act_token}", "wx_vendor_ny")
            assert vendor_c.post(
                "/api/hope/vendor/activate",
                headers=_csrf(v_sess),
                json={"activation_token": act_token, "display_name": "跨年摊主", "phone": "13800138001", "real_name": "王五"},
            ).status_code == 200
            assert not _enter(xiaolin_c, f"/q/{promo_code}", "wx_xiaolin")["has_promo_entitlement"]
            assert admin_c.post(f"/api/hope/admin/promo-codes/{promo_code}/attest", headers=admin_h,json={"evidence_ref":"TEST-VERIFIED"}).status_code == 200

            single = admin_c.get(f"/api/hope/admin/codes/{promo_code}/print.png", headers=admin_h)
            assert single.content.startswith(b"\x89PNG") and act_token.encode() not in single.content
            assert admin_c.post("/api/hope/admin/promo-batches",headers=admin_h,
                                json={"batch_name":"LIMIT","prefix":"L","count":101}).status_code == 422
            seller_qr = f"/api/hope/vendor/promotion/{promo_code}/qr.png"
            assert vendor_c.get(seller_qr).content.startswith(b"\x89PNG")  # verified no-batch historical code
            # This fixture records a separate delivery event for later daily-report assertions.
            with app.state.hope_pg.transaction("api") as conn:
                conn.execute("UPDATE promo_codes SET delivered_at=%s WHERE code=%s",(clock.now_utc(),promo_code))
            assert vendor_c.get(seller_qr).content.startswith(b"\x89PNG")
            assert xiaolin_c.get(seller_qr).status_code == 404

            # 3) Xiaolin scans active vendor QR -> quotes -> pays ¥15 (3 seats) -> CSRF enforced!
            lin_sess = _enter(xiaolin_c, f"/q/{promo_code}", "wx_xiaolin")
            assert lin_sess["has_promo_entitlement"] is True
            # Missing CSRF rejected
            assert xiaolin_c.post("/api/hope/orders", json={"quote_day": clock.now_utc().astimezone(BJ_TZ).date().isoformat(), "seat_count": 3, "unlock_date": "2027-12-24", "checkout_intent": "ci_nocsrf", "terms_version":AFTER_SALES_TERMS_VERSION, "return_entry_saved": True, "agreed_after_sales": True}).status_code == 403

            q = xiaolin_c.get("/api/hope/checkout/quote").json()
            assert q["promo_status"] == "VALID"
            assert "72 小时" in q["after_sales_notice"] and "提前通知" in q["after_sales_notice"]
            prev = xiaolin_c.post("/api/hope/orders", headers=_csrf(lin_sess),json={
                "quote_day":q["quote_day"],"seat_count":3,"unlock_date":"2027-12-24","checkout_intent":"ci_old_terms",
                "return_entry_saved": True, "agreed_after_sales":True,"terms_version":"old"})
            assert prev.status_code == 409
            missing = xiaolin_c.post("/api/hope/orders", headers=_csrf(lin_sess),json={
                "quote_day":q["quote_day"],"seat_count":3,"unlock_date":"2027-12-24","checkout_intent":"ci_no_terms",
                "return_entry_saved": True, "agreed_after_sales":True})
            assert missing.status_code == 409
            stale = xiaolin_c.post("/api/hope/orders", headers=_csrf(lin_sess), json={
                "quote_day":"2026-12-23", "seat_count":3, "unlock_date":"2027-12-24",
                "checkout_intent":"ci_stale_day", "terms_version":AFTER_SALES_TERMS_VERSION, "return_entry_saved": True, "agreed_after_sales":True})
            assert stale.status_code == 409 and "报价日期" in stale.text
            ord_res = xiaolin_c.post(
                "/api/hope/orders",
                headers=_csrf(lin_sess),
                json={"quote_day": clock.now_utc().astimezone(BJ_TZ).date().isoformat(), "seat_count": 3, "unlock_date": "2027-12-24", "checkout_intent": "ci_lin_15", "terms_version":AFTER_SALES_TERMS_VERSION, "return_entry_saved": True, "agreed_after_sales": True},
            ).json()
            assert ord_res["amount_fen"] == 1500
            assert ord_res["commission_fen"] == 300
            resumed = xiaolin_c.post("/api/hope/orders",headers=_csrf(lin_sess),json={
                "quote_day":"2026-12-23","seat_count":3,"unlock_date":"2027-12-24","checkout_intent":"ci_lin_15",
                "return_entry_saved": True, "agreed_after_sales":True,"terms_version":"prior"})
            assert resumed.json()["out_trade_no"] == ord_res["out_trade_no"]


            historical_order(app.state.hope_pg, ord_res)
            pay_res = xiaolin_c.post(
                f"/api/hope/mock/pay-success/{ord_res['out_trade_no']}",
                headers=_csrf(lin_sess),
                json={},
            ).json()
            assert pay_res["pay_status"] == "PAID"
            exp_id = pay_res["experience_id"]

            # 4) Xiaolin sends seat 2 invite + sealed note to Aning, seals seat 3 as gifted wish for Sister
            sent = xiaolin_c.get(f"/api/hope/experiences/{exp_id}/sent").json()["seats"]
            assert len(sent) == 2
            inv = xiaolin_c.post(
                f"/api/hope/seats/{sent[0]['seat_id']}/invite",
                headers=_csrf(lin_sess),
                json={"sender_display_name": "小林", "recipient_label": "阿宁", "attached_note_body": "等你登台，我坐第一排"},
            ).json()
            invite_png=xiaolin_c.get(inv["qr_png_url"])
            assert invite_png.content[:8] == b"\x89PNG\r\n\x1a\n"
            with Image.open(BytesIO(invite_png.content)) as card:
                assert card.info["Sender"] == "小林"
                assert card.info["DeadlineBeijing"].startswith("2026-12-25")
                assert card.info["UnlockDateBeijing"] == "2027-12-24"
                assert "等你登台" not in str(card.info)
            assert stranger_c.get(inv["qr_png_url"]).status_code == 401

            gift = xiaolin_c.post(
                f"/api/hope/seats/{sent[1]['seat_id']}/gift",
                headers=_csrf(lin_sess),
                json={"author_display_name": "小林", "recipient_label": "妹妹", "body": "我希望你明年拿到理想 offer！"},
            ).json()

            # 5) Xiaolin uses AI to refine own wish & seals it
            lin_mine = xiaolin_c.get("/api/hope/wishes/mine").json()["items"][0]
            lin_seat_id = lin_mine["my_seat_id"]
            initial_ai_draft_url = f"/api/hope/seats/{lin_seat_id}/draft"
            other_tab_version = xiaolin_c.get(initial_ai_draft_url).json()["draft_version"]
            # A stale tab still names the previous service. Require an updated disclosure.
            for route, arguments in [("turn", {"processing_consent":True, "user_input":"旧页"}),
                                     ("tone", {"target_tone":"gentle"})]:
                stale = xiaolin_c.post(f"/api/hope/seats/{lin_seat_id}/ai/{route}",
                    headers=_csrf(lin_sess), json={"request_id":"stale", "expected_draft_version":other_tab_version, **arguments})
                assert stale.status_code == 422
            t1 = xiaolin_c.post(
                f"/api/hope/seats/{lin_seat_id}/ai/turn",
                headers=_csrf(lin_sess),
                json={"processing_provider":"deepseek", "request_id": "t1", "expected_draft_version": other_tab_version, "user_input": "想换工作，也想有时间陪家人"},
            ).json()
            assert t1["type"] == "ask"
            assert t1["draft_version"] == other_tab_version + 1
            assert t1["current_wish"] == "想换工作，也想有时间陪家人"
            assert xiaolin_c.put(initial_ai_draft_url, headers=_csrf(lin_sess),
                json={"wish_text": "另一页的旧文稿", "expected_draft_version": other_tab_version}).status_code == 409
            pending = xiaolin_c.get(f"/api/hope/seats/{lin_seat_id}/draft").json()["pending_question"]
            assert pending == {"question": t1["question"], "options": t1["options"]}
            t2 = xiaolin_c.post(
                f"/api/hope/seats/{lin_seat_id}/ai/turn",
                headers=_csrf(lin_sess),
                json={"processing_provider":"deepseek", "request_id": "t2", "expected_draft_version": t1["draft_version"], "user_input": "能保住周末就不换了，答应带妈妈去看海", "finish_now": True},
            ).json()
            assert t2["type"] == "draft"
            lin_seal = xiaolin_c.post(
                f"/api/hope/seats/{lin_seat_id}/seal",
                headers=_csrf(lin_sess),
                json={"confirmed_explicitly": True, "expected_draft_version": xiaolin_c.get(f"/api/hope/seats/{lin_seat_id}/draft").json()["draft_version"]},
            ).json()
            # Ticket PNG is valid PNG & owner-only
            t_png = xiaolin_c.get(lin_seal["ticket_png_url"])
            assert t_png.status_code == 200 and t_png.content[:8] == b"\x89PNG\r\n\x1a\n"
            assert "看海".encode("utf-8") not in t_png.content

            # 6) Friend leaves a free blessing on Xiaolin's blessing card
            fr_sess = _enter(friend_c, f"/h5/b/{lin_seal['blessing_card_token']}", "wx_friend_ny")
            assert friend_c.post(
                f"/api/hope/blessings/{lin_seal['blessing_card_token']}",
                headers=_csrf(fr_sess),
                json={"author_display_name": "老周", "body": "祝一路顺风！", "confirmed_recipient": True},
            ).status_code == 200

            # 7) Next day noon: Aning opens invite, claims seat, leaves mutual note, seals handwritten wish
            clock.set(datetime(2026, 12, 25, 12, 0, 0, tzinfo=BJ_TZ))
            ning_sess = _enter(aning_c, f"/h5/c/{inv['token']}", "wx_aning")
            assert aning_c.get(f"/api/hope/invites/{inv['token']}").json()["status"] == "CLAIMABLE"
            claim = aning_c.post(
                f"/api/hope/invites/{inv['token']}/claim",
                headers=_csrf(ning_sess),
                json={"claimer_display_name": "阿宁"},
            ).json()
            assert claim["attached_note_bound"] is True

            assert aning_c.post(
                f"/api/hope/experiences/{exp_id}/notes",
                headers=_csrf(ning_sess),
                json={"recipient_user_id": lin_sess["user_id"], "sender_display_name": "阿宁", "body": "感谢你的支持！"},
            ).status_code == 200
            draft_url = f"/api/hope/seats/{claim['seat_id']}/draft"
            old = aning_c.get(draft_url).json()["draft_version"]
            assert aning_c.put(draft_url, headers=_csrf(ning_sess),
                json={"wish_text": "完成第一次个人独奏", "expected_draft_version": old}).status_code == 200
            assert aning_c.put(draft_url, headers=_csrf(ning_sess),
                json={"wish_text": "旧设备写下的原稿", "expected_draft_version": old}).status_code == 409
            current = aning_c.get(draft_url).json()
            assert current["current_wish"] == "完成第一次个人独奏"
            assert aning_c.post(f"/api/hope/seats/{claim['seat_id']}/seal", headers=_csrf(ning_sess),
                json={"confirmed_explicitly": True, "final_wish_override": "旧设备原稿", "expected_draft_version": old}).status_code == 409
            assert aning_c.post(f"/api/hope/seats/{claim['seat_id']}/seal", headers=_csrf(ning_sess),
                json={"confirmed_explicitly": True, "expected_draft_version": current["draft_version"],
                      "expected_target_ids": [lin_sess["user_id"]]}).status_code == 409
            assert aning_c.post(f"/api/hope/seats/{claim['seat_id']}/ai/turn", headers=_csrf(ning_sess),
                json={"processing_provider":"deepseek", "request_id": "stale-tab-ai", "user_input": "旧稿", "expected_draft_version": old}).status_code == 409
            assert aning_c.post(f"/api/hope/seats/{claim['seat_id']}/ai/tone", headers=_csrf(ning_sess),
                json={"processing_provider":"deepseek", "request_id": "stale-tab-tone", "target_tone": "gentle", "expected_draft_version": old}).status_code == 409
            assert aning_c.get(draft_url).json()["draft_version"] == current["draft_version"]
            ning_seal = aning_c.post(
                f"/api/hope/seats/{claim['seat_id']}/seal",
                headers=_csrf(ning_sess),
                json={"confirmed_explicitly": True, "expected_draft_version": aning_c.get(f"/api/hope/seats/{claim['seat_id']}/draft").json()["draft_version"]},
            ).json()

            # Worker executes fixed ¥3 split on ¥15 order!
            run_worker_cycle(app.state.hope_pg, app.state.hope_pay_gw, app.state.hope_sms, cfg, clock)
            vd = vendor_c.get("/api/hope/vendor/dashboard?period=all").json()
            assert vd["summary"]["settled_commission_fen"] == 300
            assert vd["orders"][0]["order_amount_fen"] == 1500
            assert vd["orders"][0]["commission_fen"] == 300
            assert vd["orders"][0]["payout_status"] == "已到账"

            # 8) Jump 1 full year to 2027-12-24 00:05 BJ!
            # Simulate BOTH users deleted chats / switched phones -> clear all browser cookies & re-enter via /h5!
            clock.set(datetime(2027, 12, 24, 0, 5, 0, tzinfo=BJ_TZ))
            xiaolin_c.cookies.clear()
            aning_c.cookies.clear()
            lin_s2 = _enter(xiaolin_c, "/h5", "wx_xiaolin")
            ning_s2 = _enter(aning_c, "/h5", "wx_aning")

            # Xiaolin first open -> gets ONLY revisit question -> answers -> sees full wish + note + blessing!
            lin_step1 = xiaolin_c.post(
                f"/api/hope/wishes/{lin_seal['sealed_wish_id']}/open",
                headers=_csrf(lin_s2),
                json={},
            ).json()
            assert lin_step1["stage"] == "REVISIT_QUESTION"
            assert "final_wish" not in lin_step1

            lin_step2 = xiaolin_c.post(
                f"/api/hope/wishes/{lin_seal['sealed_wish_id']}/open",
                headers=_csrf(lin_s2),
                json={"revisit_action": "ANSWER", "revisit_new_answer": "已经休假带妈妈去看海啦"},
            ).json()
            assert lin_step2["stage"] == "OPENED"
            assert lin_step2["revisit_new_answer"] == "已经休假带妈妈去看海啦"

            lin_items = xiaolin_c.get(f"/api/hope/experiences/{exp_id}/open-items").json()
            assert lin_items["received_notes"][0]["body"] == "感谢你的支持！"
            assert lin_items["free_blessings"][0]["body"] == "祝一路顺风！"

            # Xiaolin reissues gifted wish card to Sister on unlock day -> short code confirm -> Sister opens!
            reissued = xiaolin_c.post(f"/api/hope/gifts/{gift['gift_id']}/reissue", headers=_csrf(lin_s2), json={}).json()
            sis_sess = _enter(sister_c, f"/h5/g/{reissued['card_token']}", "wx_sister")
            apply_res = sister_c.post(
                f"/api/hope/gifts/card/{reissued['card_token']}/apply",
                headers=_csrf(sis_sess),
                json={"applicant_display_name": "妹妹"},
            ).json()
            assert xiaolin_c.post(
                f"/api/hope/gifts/claims/{apply_res['claim_request_id']}/confirm",
                headers=_csrf(lin_s2),
                json={"verify_code": apply_res["verify_code"]},
            ).json()["can_open_immediately"] is True
            sis_items = sister_c.get(f"/api/hope/experiences/{exp_id}/open-items").json()
            assert sis_items["gifts"][0]["body"] == "我希望你明年拿到理想 offer！"

            # Aning opens handwritten wish directly & reads Xiaolin's note
            ning_open = aning_c.post(
                f"/api/hope/wishes/{ning_seal['sealed_wish_id']}/open",
                headers=_csrf(ning_s2),
                json={},
            ).json()
            assert ning_open["stage"] == "OPENED" and ning_open["revisit_status"] == "NO_QUESTION"
            ning_items = aning_c.get(f"/api/hope/experiences/{exp_id}/open-items").json()
            assert ning_items["received_notes"][0]["body"] == "等你登台，我坐第一排"

            return_card = f"/api/hope/experiences/{exp_id}/return-card.png"
            assert sister_c.get(return_card).content.startswith(b"\x89PNG")
            assert aning_c.get(return_card).content.startswith(b"\x89PNG")
            blessing = xiaolin_c.get(f"/api/hope/experiences/{exp_id}/open-items").json()["free_blessings"][0]
            assert xiaolin_c.post("/api/hope/reports",headers=_csrf(lin_s2),json={
                "target_type":"FREE_BLESSING","target_id":blessing["blessing_id"],"reason":"合成测试举报",
            }).status_code == 200

            # Stranger scanning /h5 sees ZERO wishes and gets 403 on ticket/wish!
            _enter(stranger_c, "/h5", "wx_stranger_ny")
            assert stranger_c.get("/api/hope/wishes/mine").json()["items"] == []
            assert stranger_c.get(lin_seal["ticket_png_url"]).status_code == 403
            assert stranger_c.get(return_card).status_code == 404

            # Admin session elapsed while advancing a year. Sign in again for reporting.
            assert admin_c.get("/api/hope/admin/session").status_code == 401
            tok = admin_c.post("/api/hope/admin/login", headers={"Origin": cfg.public_base_url}, json={"password": cfg.admin_password}).json()["csrf_token"]
            admin_h = {"Origin": cfg.public_base_url, "X-CSRF-Token": tok}
            # Admin reconciliation & metrics check
            rec = admin_c.get("/api/hope/admin/reconciliation?day=2026-12-24", headers=admin_h).json()
            assert rec["orders"]["paid_orders"] == 1
            assert rec["orders"]["gross_paid_fen"] == 1500
            assert rec["splits"]["actual_split_fen"] == 300
            assert rec["diff_expected_minus_actual_split_fen"] == 0
            flow_url = "/api/hope/admin/cash-flow"
            assert xiaolin_c.get(flow_url).status_code == 401
            assert admin_c.get(flow_url+"?undated=true", headers=admin_h).json()["summary"]["split"]["count"] == 1
            # Synthetic channel facts arrive after midnight, regardless of worker processing time.
            with app.state.hope_pg.transaction("api") as conn:
                oid = conn.execute("SELECT order_id FROM experiences WHERE id=%s",(exp_id,)).fetchone()["order_id"]
                ref_time = datetime(2026,12,25,0,5,tzinfo=BJ_TZ)
                conn.execute("UPDATE profit_sharing_intents SET channel_event_at=%s WHERE order_id=%s",
                             (datetime(2026,12,25,0,0,30,tzinfo=BJ_TZ),oid))
                conn.execute("""INSERT INTO refunds(out_refund_no,wx_refund_id,order_id,
                    requested_fen,actual_refund_fen,status,requested_at,succeeded_at,
                    created_at,updated_at,channel_event_at,attribution_verified_at)
                    VALUES ('rf-flow','wx-rf-flow',%s,1000,1000,'SUCCESS',%s,%s,%s,%s,%s,%s)""",
                    (oid, ref_time, ref_time, ref_time, ref_time, ref_time, ref_time))
            with app.state.hope_pg.transaction("api") as conn:
                conn.execute("UPDATE orders SET pay_status='ANOMALY_REVIEW', anomaly_reason='REFUND_FACT_OVERCOMMITTED_MANUAL_REVIEW' WHERE id=%s", (oid,))
            day1 = admin_c.get(flow_url+"?day=2026-12-24", headers=admin_h).json()
            day2 = admin_c.get(flow_url+"?day=2026-12-25", headers=admin_h).json()
            assert day1["net_amount_fen"] == 1500 and day1["summary"]["split"]["count"] == 0
            assert day2["summary"]["payment"]["count"] == 0
            assert day2["summary"]["refund"]["amount_fen"] == 1000
            assert day2["summary"]["split"]["amount_fen"] == 300
            assert day2["net_amount_fen"] == -1300
            assert [e["type"] for e in day2["events"]] == ["refund","split"]
            assert day2["events"] == admin_c.get(flow_url+"?day=2026-12-25",headers=admin_h).json()["events"]
            report_url="/api/hope/admin/reports/"
            assert xiaolin_c.get(report_url+"orders").status_code == 401
            dates="?start=2026-12-24&end=2026-12-25"
            rep=admin_c.get(report_url+"orders"+dates,headers=admin_h)
            assert rep.status_code==200,rep.text
            summary=rep.json()["summary"]
            assert summary["gross_fen"]==1500 and summary["refund_fen"]==1000
            assert summary["reference_balance_fen"]==200 and summary["promotion"]["converted_visits"]==1
            assert summary["expected_fen"] == summary["settled_fen"]+summary["processing_fen"]+summary["verify_fen"]
            legacy=admin_c.get("/api/hope/admin/reconciliation?day=2026-12-24",headers=admin_h).json()
            assert legacy["orders"]["gross_paid_fen"] == summary["gross_fen"]
            assert legacy["orders"]["expected_split_fen"] == legacy["splits"]["actual_split_fen"] == 300
            assert legacy["refunds"]["total_refunded_fen"] == summary["refund_fen"]
            assert legacy["exceptions"][0]["review_status"] == "PAYMENT_REVIEW"
            assert legacy["orders"]["paid_orders"] == summary["paid_count"] == 1
            with app.state.hope_pg.transaction("api") as conn:
                conn.execute("UPDATE orders SET pay_status='REFUNDED' WHERE id=%s", (oid,))
            refunded = admin_c.get("/api/hope/admin/reconciliation?day=2026-12-24",headers=admin_h).json()
            assert refunded["orders"]["paid_orders"] == refunded["orders"]["refunded_orders"] == summary["paid_count"]
            with app.state.hope_pg.transaction("api") as conn:
                conn.execute("UPDATE orders SET pay_status='ANOMALY_REVIEW' WHERE id=%s", (oid,))
            assert summary["promotion"]["period_delivered"] >= 1
            assert summary["promotion"]["period_bound"] >= 1
            assert summary["promotion"]["available"] >= 1


            pay_dates="?start=2026-12-25&end=2026-12-25"
            vendor_events=vendor_c.get("/api/hope/vendor/reports/funds"+pay_dates).json()["items"]
            assert len(vendor_events)==2
            assert all(e["case_ref"] and "order_no" not in e and ord_res["out_trade_no"] not in e["row_id"]
                       for e in vendor_events)

            assert admin_c.get(report_url+"funds"+pay_dates,headers=admin_h).json()["summary"]["split_fen"]==300
            day_two = admin_c.get(report_url+"orders"+pay_dates,headers=admin_h).json()["summary"]
            assert day_two["gross_fen"] == 0
            assert day_two["promotion"]["period_delivered"] == day_two["promotion"]["period_bound"] == 0
            assert day_two["promotion"]["available"] == summary["promotion"]["available"]
            codes=admin_c.get(report_url+"codes"+dates,headers=admin_h).json()
            assert codes["summary"]["rows"] == 2
            assert set(x["code"] for x in codes["items"]) == set(x["code"] for x in batch)
            assert sum(x["paid_count"] for x in codes["items"])==1
            assert sum(x["visits"] for x in codes["items"])==1
            ranking=admin_c.get(report_url+"vendors"+dates+"&sort=gross",headers=admin_h)
            assert ranking.status_code==200, ranking.text
            assert ranking.json()["items"][0]["gross_fen"] == 1500
            assert ranking.json()["items"][0]["visitors"] == 1
            assert vendor_c.get("/api/hope/vendor/reports/vendors"+dates).status_code == 403

            admin_html = admin_c.get("/h5/admin").text
            assert 'id="ops-summary-query"' in admin_html and 'data-panel="ops-payments"' in admin_html
            assert admin_c.get("/h5/static/reports.js").status_code==200
            assert "usage" not in summary
            assert "usage" not in admin_c.get(report_url+"orders",headers=admin_h).json()["summary"]
            assert "usage" not in vendor_c.get("/api/hope/vendor/reports/orders"+dates).json()["summary"]
            case_ref = vendor_events[0]["case_ref"]
            assert admin_c.get(report_url+"orders"+dates+"&search="+case_ref,headers=admin_h).json()["items"][0]["order_no"] == ord_res["out_trade_no"]
            drill = {"search":case_ref,"crossday":True,"start":"2026-12-24","end":"2026-12-24"}
            joined = admin_c.get(report_url+"funds",params=drill,headers=admin_h).json()
            assert joined["range_mode"]=="ORDER_LIFETIME" and joined["from"] is joined["to"] is None
            assert joined["filters"]["search"]==case_ref and joined["filters"]["start"]=="2026-12-24"
            export=admin_c.get(report_url+"funds/export",params=drill|{"snapshot":joined["snapshot"]},headers=admin_h)
            book=list(csv_parser.reader(StringIO(export.text)))
            assert book[1][1:3] == ["",""] and "该订单全周期" in book[1][3]
            assert case_ref in book[1][4] and len(book[3:])==3
            assert {x[0].split("T")[0].split(" ")[0] for x in book[3:]}=={"2026-12-24","2026-12-25"}
            assert {e["event_type"] for e in joined["items"]} == {"PAYMENT","SPLIT","REFUND"}
            check = f"/api/hope/admin/orders/{case_ref}/channel-check"
            assert xiaolin_c.post(check,headers=_csrf(lin_s2)).status_code == 401
            with app.state.hope_pg.transaction("api") as conn:
                stored=conn.execute("SELECT * FROM orders WHERE id=%s",(oid,)).fetchone()
            provider={"trade_state":"SUCCESS","out_trade_no":stored["out_trade_no"],"mchid":cfg.wxpay_mchid,
                      "appid":cfg.wx_appid,"transaction_id":stored["transaction_id"],"payer":{"openid":stored["buyer_openid"]},
                      "amount":{"currency":"CNY","total":1500,"payer_total":1500},"success_time":stored["paid_at"].isoformat()}
            monkeypatch.setattr(app.state.hope_pay_gw,"query_order",lambda **_: PayResult(200,"private provider detail",provider))
            report = admin_c.post(check,headers=admin_h)
            assert report.status_code == 200, report.text
            assert report.json()["mock"] is True and report.json()["split"]["outcome"] == "SUCCESS"
            assert report.json()["payment"]["matches_local"] is True
            assert report.json()["payment"]["evidence"]["currency"]=="CNY"
            assert report.json()["payment"]["evidence"]["payer_fen"]==1500
            assert "wx_vendor" not in report.text and stored["buyer_openid"] not in report.text
            operator_ref=report.json()["operator_session"]
            assert operator_ref.startswith("OPS-")
            provider["amount"]["payer_total"]=1499
            provider["amount"]["currency"]="USD"
            later=admin_c.post(check,headers=admin_h).json()
            assert {"CURRENCY","CUSTOMER_PAID"} <= set(later["payment"]["differences"])
            history=admin_c.get(check,headers=admin_h).json()["items"]
            assert len(history)==2 and all(r["operator_session"]==operator_ref for r in history)
            assert xiaolin_c.get(check).status_code == 401
            assert history[0]["payment"]["evidence"]["currency"] is None
            assert "private provider detail" not in str(history)
            returned=vendor_c.get("/api/hope/vendor/dashboard?period=all").json()["summary"]
            assert returned["expected_fen"] == summary["expected_fen"] and returned["settled_commission_fen"] == summary["settled_fen"]
            current=vendor_c.get("/api/hope/vendor/dashboard").json()["summary"]
            assert current["eligible_orders"] == 0
            narrow=admin_c.get(report_url+"funds",params={"from_time":"2026-12-24T23:59:00","to_time":"2026-12-25T00:05:00"},headers=admin_h).json()
            assert narrow["summary"]["split_fen"] == 300 and narrow["summary"]["refund_fen"] == 0
            vendor_url="/api/hope/vendor/reports/orders"
            vrep=vendor_c.get(vendor_url+dates)
            assert vrep.status_code==200,vrep.text
            assert "customer_fen" not in vrep.json()["items"][0]
            assert "reference_balance_fen" not in vrep.json()["summary"]
            assert vendor_c.get(vendor_url+dates+"&vendor_id=99999999").status_code == 403
            assert xiaolin_c.get(vendor_url+dates).status_code == 403
            csv_response=admin_c.get(report_url+"orders/export"+dates,headers=admin_h)
            assert csv_response.status_code==200 and "amount_fen(分)" in csv_response.text
            assert rep.json()["items"][0]["order_no"] in csv_response.text
            from app.hope import reporting
            original = reporting.PAGE_SIZE
            try:
                reporting.PAGE_SIZE=1
                first=admin_c.get(report_url+"codes"+dates,headers=admin_h).json()
                next_args={"start":"2026-12-24","end":"2026-12-25","cursor":first["next_cursor"]}
                # Freeze status rows and money facts before mutation, then use the same snapshots for pagination/export.
                old_orders=rep.json()
                old_funds=admin_c.get(report_url+"funds"+pay_dates,headers=admin_h).json()
                with app.state.hope_pg.transaction("api") as conn:
                    conn.execute("UPDATE promo_codes SET label='REPAINTED_AFTER_SNAPSHOT'")
                    conn.execute("""INSERT INTO refunds(out_refund_no,wx_refund_id,order_id,
                       requested_fen,actual_refund_fen,status,requested_at,succeeded_at,
                       created_at,updated_at,channel_event_at,attribution_verified_at)
                       VALUES ('rf-later','wx-rf-later',%s,100,100,'SUCCESS',%s,%s,%s,%s,%s,%s)""",
                       (oid,ref_time,ref_time,ref_time,ref_time,ref_time,ref_time))
                funds_csv=admin_c.get(report_url+"funds/export"+pay_dates+"&snapshot="+old_funds["snapshot"],headers=admin_h)
                assert funds_csv.status_code == 200 and ",1000," in funds_csv.text and "rf-later" not in funds_csv.text
                old_again=admin_c.get(report_url+"orders"+dates+"&snapshot="+old_orders["snapshot"],headers=admin_h).json()
                new_orders=admin_c.get(report_url+"orders"+dates,headers=admin_h).json()
                assert old_again["summary"]["refund_fen"]==1000 and new_orders["summary"]["refund_fen"]==1100
                assert vendor_c.get(vendor_url+dates+"&snapshot="+old_orders["snapshot"]).status_code==404
                assert other_admin.post("/api/hope/admin/login",json={"password":cfg.admin_password},headers={"Origin":cfg.public_base_url}).status_code==200
                assert other_admin.get(report_url+"orders"+dates+"&snapshot="+old_orders["snapshot"]).status_code==404
                last=admin_c.get(report_url+"codes",params=next_args,headers=admin_h).json()
                assert len(first["items"])==len(last["items"])==1
                assert first["items"][0]["row_id"] != last["items"][0]["row_id"]
                assert last["items"][0]["label"] != "REPAINTED_AFTER_SNAPSHOT"
                assert last["summary"] == first["summary"]
                old_codes_csv=admin_c.get(report_url+"codes/export"+dates+"&snapshot="+first["snapshot"],headers=admin_h)
                assert old_codes_csv.status_code==200 and "REPAINTED_AFTER_SNAPSHOT" not in old_codes_csv.text

                assert admin_c.get(report_url+"codes",params={**next_args,"batch":"different"},headers=admin_h).status_code==422
                assert reporting._csv_value(" =1+1") == "' =1+1"
            finally:
                reporting.PAGE_SIZE=original
            clock.advance(minutes=4)
            assert admin_c.get(report_url+"orders"+dates+"&snapshot="+old_orders["snapshot"],headers=admin_h).status_code==404
            met = admin_c.get("/api/hope/admin/metrics", headers=admin_h).json()
            assert met["funnel"]["buyer_sealed"] is None
            assert met["funnel"]["companion_sealed"] is None
            assert met["funnel"]["opened_wishes"] is None


def test_edge_cases_anomaly_out_of_order_inflight_split_recovery_and_cross_vendor():
    """
    Covers remaining Tech §7 edge cases:
    - Out-of-order CLOSED notify after PAID never regresses state
    - Paid order with invalid unlock_date for actual paid_at -> ANOMALY_REVIEW (no silent date mutation, no auto split)
    - Worker crash mid-split (status=PROCESSING) recovers by querying original out_order_no, NEVER creating a second split
    - Cross-vendor QR swap never alters prior order's distributor snapshot
    """
    from app.hope.jobs import claim_due_jobs
    from app.hope.orders import confirm_payment_from_wx_payload
    from app.hope.profit_sharing import execute_profit_share_job
    from app.wechat_pay import PayResult

    start = datetime(2026, 12, 24, 21, 0, 0, tzinfo=BJ_TZ)
    with isolated_test_schema() as dsn:
        clock = Clock(start)
        cfg = make_test_hope_settings(dsn)
        app = create_hope_app(cfg, clock=clock, ai_provider=MockAIGuideProvider(), sms_provider=MockSmsProvider())

        with (
            TestClient(app, base_url=cfg.public_base_url) as admin_c,
            TestClient(app, base_url=cfg.public_base_url) as v1_c,
            TestClient(app, base_url=cfg.public_base_url) as v2_c,
            TestClient(app, base_url=cfg.public_base_url) as buyer_c,
        ):
            tok = admin_c.post("/api/hope/admin/login", headers={"Origin": cfg.public_base_url}, json={"password": cfg.admin_password}).json()["csrf_token"]
            admin_h = {"Origin": cfg.public_base_url, "X-CSRF-Token": tok}
            batch = admin_c.post(
                "/api/hope/admin/promo-batches",
                headers=admin_h,
                json={"batch_name": "EDGE", "prefix": "ED", "count": 2},
            ).json()["items"]

            s_v1 = _enter(v1_c, f"/h5/vendor/activate/{batch[0]['activation_token']}", "wx_v1")
            assert v1_c.post(
                "/api/hope/vendor/activate",
                headers=_csrf(s_v1),
                json={"activation_token": batch[0]["activation_token"], "display_name": "V1", "real_name": "甲"},
            ).status_code == 200
            assert admin_c.post(f"/api/hope/admin/promo-codes/{batch[0]['code']}/attest", headers=admin_h,json={"evidence_ref":"TEST-VERIFIED"}).status_code == 200

            s_v2 = _enter(v2_c, f"/h5/vendor/activate/{batch[1]['activation_token']}", "wx_v2")
            assert v2_c.post(
                "/api/hope/vendor/activate",
                headers=_csrf(s_v2),
                json={"activation_token": batch[1]["activation_token"], "display_name": "V2", "real_name": "乙"},
            ).status_code == 200
            assert admin_c.post(f"/api/hope/admin/promo-codes/{batch[1]['code']}/attest", headers=admin_h,json={"evidence_ref":"TEST-VERIFIED"}).status_code == 200

            # 1) Buyer scans V1 and creates order 1 -> swaps to scan V2 -> order 1 STILL belongs to V1!
            b_v1 = _enter(buyer_c, f"/q/{batch[0]['code']}", "wx_b_edge")
            o1 = buyer_c.post(
                "/api/hope/orders",
                headers=_csrf(b_v1),
                json={"quote_day": clock.now_utc().astimezone(BJ_TZ).date().isoformat(), "seat_count": 2, "unlock_date": "2027-12-24", "checkout_intent": "ci_v1_ord", "terms_version":AFTER_SALES_TERMS_VERSION, "return_entry_saved": True, "agreed_after_sales": True},
            ).json()

            historical_order(app.state.hope_pg, o1, unlock="2027-06-24")
            b_v2 = _enter(buyer_c, f"/q/{batch[1]['code']}", "wx_b_edge")
            o2 = buyer_c.post(
                "/api/hope/orders",
                headers=_csrf(b_v2),
                json={"quote_day": clock.now_utc().astimezone(BJ_TZ).date().isoformat(), "seat_count": 2, "unlock_date": "2027-12-24", "checkout_intent": "ci_v2_ord", "terms_version":AFTER_SALES_TERMS_VERSION, "return_entry_saved": True, "agreed_after_sales": True},
            ).json()

            # Order 1 paid at 2026-12-25 00:00:05 with unlock_date=2027-06-24 (< 6 months from Dec 25!) -> ANOMALY_REVIEW!
            res_anom = confirm_payment_from_wx_payload(
                app.state.hope_pg,
                cfg,
                clock,
                resource={
                    "appid": cfg.wx_appid,
                    "mchid": cfg.wxpay_mchid,
                    "out_trade_no": o1["out_trade_no"],
                    "transaction_id": "TX_ANOM_001",
                    "trade_state": "SUCCESS",
                    "payer": {"openid": "wx_b_edge"},
                    "amount": {"total": 1000, "payer_total": 1000, "currency": "CNY"},
                    "success_time": datetime(2026, 12, 25, 0, 0, 5, tzinfo=BJ_TZ).isoformat(),
                },
            )
            assert res_anom["pay_status"] == "ANOMALY_REVIEW"
            assert "UNLOCK_DATE_INVALID_FOR_PAID_AT" in res_anom["anomaly_reason"]

            # Order 2 paid normally -> out-of-order CLOSED notify MUST NOT regress PAID!
            confirm_payment_from_wx_payload(
                app.state.hope_pg,
                cfg,
                clock,
                resource={
                    "appid": cfg.wx_appid,
                    "mchid": cfg.wxpay_mchid,
                    "out_trade_no": o2["out_trade_no"],
                    "transaction_id": "TX_O2_001",
                    "trade_state": "SUCCESS",
                    "payer": {"openid": "wx_b_edge"},
                    "amount": {"total": 1000, "payer_total": 1000, "currency": "CNY"},
                    "success_time": start.isoformat(),
                },
            )
            out_of_order = confirm_payment_from_wx_payload(
                app.state.hope_pg,
                cfg,
                clock,
                resource={
                    "out_trade_no": o2["out_trade_no"],
                    "trade_state": "CLOSED",
                },
            )
            assert out_of_order["pay_status"] == "PAID"

            # Verify V1 & V2 snapshots untouched (O1 -> wx_v1, O2 -> wx_v2)
            with app.state.hope_pg.transaction("api") as conn:
                r1 = conn.execute("SELECT distributor_openid FROM orders WHERE out_trade_no = %s", (o1["out_trade_no"],)).fetchone()
                r2 = conn.execute("SELECT distributor_openid FROM orders WHERE out_trade_no = %s", (o2["out_trade_no"],)).fetchone()
                assert r1["distributor_openid"] == "wx_v1"
                assert r2["distributor_openid"] == "wx_v2"
                # Anomaly order MUST NOT have a split intent!
                assert conn.execute("SELECT COUNT(*) AS c FROM profit_sharing_intents WHERE out_trade_no = %s", (o1["out_trade_no"],)).fetchone()["c"] == 0

            # 2) Simulate worker crash mid-split (intent stuck in PROCESSING after lease expires)
            route="/api/hope/vendor/reports/orders?start=2026-12-24&end=2026-12-25"
            v1_report=v1_c.get(route).json()
            v2_report=v2_c.get(route).json()
            with app.state.hope_pg.transaction("api") as conn:
                ref1,ref2=[str(conn.execute("SELECT vendor_case_ref FROM orders WHERE out_trade_no=%s",
                                           (o["out_trade_no"],)).fetchone()["vendor_case_ref"]) for o in (o1,o2)]
            assert [row["case_ref"] for row in v1_report["items"]]==[ref1]
            assert [row["case_ref"] for row in v2_report["items"]]==[ref2]
            assert o1["out_trade_no"] not in str(v1_report) and o2["out_trade_no"] not in str(v2_report)
            assert not v1_c.get(route+"&search="+ref2).json()["items"]
            assert v1_report["summary"]["paid_count"]==0 and v1_report["summary"]["anomaly_count"]==1
            assert v2_report["summary"]["paid_count"]==1
            assert v2_report["summary"]["promotion"]["converted_visits"]==1
            # Recovery MUST call query_profitsharing on SAME out_order_no and NEVER call request_profitsharing again!
            clock.advance(seconds=70)
            with app.state.hope_pg.transaction("worker") as conn:
                intent = conn.execute(
                    "UPDATE profit_sharing_intents SET status = 'PROCESSING', attempts = 1 WHERE out_trade_no = %s RETURNING out_order_no",
                    (o2["out_trade_no"],),
                ).fetchone()
                out_order_no = intent["out_order_no"]

            pay_gw = app.state.hope_pay_gw
            pay_gw.register_mock_expected(
                out_order_no=out_order_no,
                transaction_id="TX_O2_001",
                receiver_type="PERSONAL_OPENID",
                account="wx_v2",
                amount=300,
            )
            req_called = []
            orig_req = pay_gw.request_profitsharing
            pay_gw.request_profitsharing = lambda **kw: (req_called.append(kw), PayResult(500, "", {}))[1]  # type: ignore[assignment]
            try:
                jobs = claim_due_jobs(app.state.hope_pg, job_types=["PROFIT_SHARE"], worker_id="w_rec", clock=clock)
                assert len(jobs) == 1
                out = execute_profit_share_job(app.state.hope_pg, pay_gw, cfg, clock, jobs[0])
                assert out["outcome"] == "SUCCESS"
                assert req_called == []  # Queried original out_order_no, NEVER re-issued a split request!
            finally:
                pay_gw.request_profitsharing = orig_req  # type: ignore[assignment]


def test_payment_recheck_requires_provider_confirmation_before_retry(monkeypatch):
    clock = Clock(datetime(2026, 12, 24, 19, 30, tzinfo=BJ_TZ))
    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn)
        app = create_hope_app(cfg, clock=clock)
        with TestClient(app, base_url=cfg.public_base_url) as buyer:
            session = _enter(buyer, "/h5", "receipt_pending_buyer")
            created = buyer.post("/api/hope/orders", headers=_csrf(session), json={
                "quote_day": "2026-12-24", "seat_count": 2, "unlock_date": "2027-12-24",
                "checkout_intent": "pending_no_second_charge", "terms_version": AFTER_SALES_TERMS_VERSION,
                "return_entry_saved": True, "agreed_after_sales": True,
            })
            assert created.status_code == 200
            number = created.json()["out_trade_no"]
            gateway = app.state.hope_pay_gw
            url = "/api/hope/orders/" + number
            not_paid = buyer.get(url).json()
            assert not_paid["unpaid_confirmed"] and not_paid["cashier_eligible"] and not_paid["pay_params"]
            for status, trade in [(200, "USERPAYING"), (200, "UNKNOWN"), (502, "NOTPAY"), (404, "")]:
                def reply(*, out_trade_no):
                    assert out_trade_no == number
                    return PayResult(status, "", {
                        "appid": cfg.wx_appid, "mchid": cfg.wxpay_mchid,
                        "out_trade_no": number, "trade_state": trade,
                    })
                monkeypatch.setattr(gateway, "query_order", reply)
                result = buyer.get(url)
                assert result.status_code == 200
                receipt = result.json()
                assert receipt["pay_status"] == "UNPAID" and not receipt["unpaid_confirmed"]
                assert not receipt["cashier_eligible"] and not receipt["cashier_ttl_ms"]
                assert receipt["pay_params"] is None
            with app.state.hope_pg.transaction("api") as conn:
                assert conn.execute("SELECT COUNT(*) AS n FROM orders").fetchone()["n"] == 1
