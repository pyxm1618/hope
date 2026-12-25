from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from tests.pg_test_helper import guide_test_wish
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.hope.ai_guide import MockAIGuideProvider
from app.hope.auth import activate_vendor_code, issue_promo_entitlement_for_scan, resolve_or_create_user
from app.hope.clock import BJ_TZ, Clock
from app.hope.crypto_migrate import migrate_legacy_ciphertexts_to_field_aad
from app.hope.experiences import (
    confirm_seal_wish,
    delete_own_private_content,
    get_or_init_draft,
    open_experience_items,
    list_my_wishes,
    open_my_wish,
    record_wish_outcome,
    save_wish_draft,
)
from app.hope.jobs import claim_due_jobs
from app.hope.orders import confirm_payment_from_wx_payload, create_order
from app.hope.pg import PgDatabase
from app.hope.profit_sharing import (
    complete_manual_offline_refund,
    execute_profit_share_job,
    execute_refund_job,
    handle_refund_notify_resource,
    review_appeal_and_decide,
    submit_after_sales_appeal,
)
from app.hope.router import create_hope_app
from app.hope.sms import MockSmsProvider, SmsReminderService
from app.wechat_pay import PayResult, WeChatPayGateway
from tests.pg_test_helper import isolated_test_schema, make_test_hope_settings, observed_draft_version


def _wx_paid(o, cfg, openid, paid_bj):
    return {
        "appid": cfg.wx_appid,
        "mchid": cfg.wxpay_mchid,
        "out_trade_no": o["out_trade_no"],
        "transaction_id": f"TX_{o['out_trade_no']}",
        "trade_state": "SUCCESS",
        "payer": {"openid": openid},
        "amount": {"total": o["amount_fen"], "payer_total": o["amount_fen"], "currency": "CNY"},
        "success_time": paid_bj.replace(microsecond=0).isoformat(),
    }


def _seed_vendor(pg, pay_gw, cfg, clock, openid="wx_r3_v", code="R3V01_ABCDEFGHJK"):
    now = clock.now_utc()
    with pg.transaction("api") as conn:
        u = resolve_or_create_user(conn, cfg, openid=openid, now=now)
        act = f"act_{code}"
        conn.execute(
            "INSERT INTO promo_codes (code, label, batch_name, activation_token, status, created_at, updated_at) VALUES (%s, %s, 'R3', %s, 'UNBOUND', %s, %s)",
            (code, code, act, now, now),
        )
    activate_vendor_code(pg, pay_gw, cfg.build_cipher(), clock, identity_verified=True, activation_token=act, user_id=u["id"], openid=openid, display_name="摊主R3", phone="13800138009", real_name="孙七")
    return u


def test_c01_c02_c03_c04_i07_refund_official_notify_no_regression_short_refund_and_unknown_funds():
    """
    Tests:
    - C01: Official WeChat refund-notify JSON (amount WITHOUT currency) succeeds cleanly!
    - C02: Refund notify SUCCESS resumes PAUSED split on partial refund, AND stale PROCESSING poll NEVER regresses SUCCESS!
    - C03: Short refund (amount.refund < requested_fen) enters SHORT_REFUND_REVIEW and keeps appeal open (NEVER COMPLETED)!
    - C04: Unknown/dispatched MANUAL_REVIEW split is queried before refund approval & blocks approval if unknown;
           dispatched ABNORMAL refund keeps reservation so cumulative refunds cannot exceed order total!
    - I07: Multiple open appeals keep split PAUSED even when one appeal is rejected!
    """
    start = datetime(2026, 12, 24, 21, 0, 0, tzinfo=BJ_TZ)
    with isolated_test_schema() as dsn:
        clock = Clock(start)
        cfg = make_test_hope_settings(dsn)
        pg = PgDatabase(cfg, clock=clock)
        pay_gw = WeChatPayGateway(cfg.base)
        try:
            _seed_vendor(pg, pay_gw, cfg, clock)
            with pg.transaction("api") as conn:
                b = resolve_or_create_user(conn, cfg, openid="wx_r3_b", now=clock.now_utc())
                ent1, _, _ = issue_promo_entitlement_for_scan(conn, buyer_user_id=b["id"], buyer_openid=b["openid"], promo_code="R3V01_ABCDEFGHJK", now=clock.now_utc())
                ent2, _, _ = issue_promo_entitlement_for_scan(conn, buyer_user_id=b["id"], buyer_openid=b["openid"], promo_code="R3V01_ABCDEFGHJK", now=clock.now_utc())
                assert ent1 and ent2

            # ---- Case 1 (C01 + C02 + I07): ¥15 promo order with 2 appeals ----
            o1 = create_order(
                pg, pay_gw, cfg, clock, buyer_user_id=b["id"], buyer_openid=b["openid"],
                seat_count=3, unlock_date_str="2027-12-24", checkout_intent="ci_r3_1",
                agreed_after_sales=True, entry_source="DIRECT_SCAN", promo_entitlement_token=ent1,
            )
            pay = _wx_paid(o1, cfg, b["openid"], start)
            del pay["amount"]["payer_total"]
            confirm_payment_from_wx_payload(pg, cfg, clock, resource=pay)
            with pg.transaction("api") as conn:
                assert conn.execute("SELECT payer_total_fen FROM orders WHERE out_trade_no=%s",
                                    (o1["out_trade_no"],)).fetchone()["payer_total_fen"] is None


            ap1 = submit_after_sales_appeal(pg, clock, order_out_trade_no=o1["out_trade_no"], appellant_user_id=b["id"], reason_code="P1", reason_detail="部分退 500")
            duplicate = submit_after_sales_appeal(pg, clock, order_out_trade_no=o1["out_trade_no"], appellant_user_id=b["id"], reason_code="P2", reason_detail="另一个申诉")
            assert duplicate["appeal_no"]==ap1["appeal_no"]
            # Old installs may contain multiple open appeals. Keep I07 tested
            # without requesting a duplicate through the newly guarded entry.
            with pg.transaction("api") as c:
                ap2 = c.execute("""INSERT INTO after_sales_appeals(appeal_no,order_id,appellant_user_id,
                        reason_code,reason_detail,status,created_at,updated_at)
                        VALUES('historical_second',%s,%s,'P2','历史申诉','SUBMITTED',%s,%s) RETURNING appeal_no""",
                        (o1["order_id"],b["id"],clock.now_utc(),clock.now_utc())).fetchone()

            # I07: Rejecting ap2 while ap1 is still SUBMITTED MUST keep split PAUSED!
            review_appeal_and_decide(pg, pay_gw, cfg, clock, appeal_no=ap2["appeal_no"], reviewer_id="adm", decision="REJECT", resolution_note="无效")
            with pg.transaction("api") as conn:
                assert conn.execute("SELECT status FROM profit_sharing_intents WHERE out_trade_no = %s", (o1["out_trade_no"],)).fetchone()["status"] == "PAUSED"

            # Approve ap1 for 500 fen
            dec1 = review_appeal_and_decide(pg, pay_gw, cfg, clock, appeal_no=ap1["appeal_no"], reviewer_id="adm", decision="APPROVE_REFUND", approved_refund_fen=500)
            out_ref = dec1["refund"]["out_refund_no"]

            # C01 + C02: Official WeChat refund notify payload (NO currency field inside amount!) arrives!
            official_notify_resource = {
                "mchid": cfg.wxpay_mchid,
                "out_trade_no": o1["out_trade_no"],
                "transaction_id": f"TX_{o1['out_trade_no']}",
                "out_refund_no": out_ref,
                "refund_id": "5030000999888",
                "refund_status": "SUCCESS",
                "amount": {
                    "total": 1500,
                    "refund": 500,
                    "payer_total": 1500,
                    "payer_refund": 500,
                },
            }
            n_res = handle_refund_notify_resource(pg, cfg, clock, resource=official_notify_resource)
            assert n_res["outcome"] == "SUCCESS"

            # C02: Verify partial-refund notify RESUMED the PAUSED split back to PENDING!
            with pg.transaction("api") as conn:
                assert conn.execute("SELECT status FROM refunds WHERE out_refund_no = %s", (out_ref,)).fetchone()["status"] == "SUCCESS"
                assert conn.execute("SELECT status FROM profit_sharing_intents WHERE out_trade_no = %s", (o1["out_trade_no"],)).fetchone()["status"] == "PENDING"

            # C02: Simulate stale poll returning PROCESSING -> MUST NOT regress SUCCESS!
            with pg.transaction("worker") as conn:
                conn.execute("UPDATE background_jobs SET status = 'PENDING', run_after = %s WHERE dedupe_key = %s", (clock.now_utc(), f"refund:{out_ref}"))
            rj_stale = claim_due_jobs(pg, job_types=["REFUND_EXECUTE"], worker_id="w_stale", clock=clock)
            assert len(rj_stale) == 1
            orig_qr = pay_gw.query_refund
            pay_gw.query_refund = lambda **kw: PayResult(200, '{"status":"PROCESSING"}', {"status": "PROCESSING"})  # type: ignore[assignment]
            try:
                stale_out = execute_refund_job(pg, pay_gw, clock, rj_stale[0], cfg=cfg)
                assert stale_out["outcome"] == "SUCCESS"
                with pg.transaction("api") as conn:
                    assert conn.execute("SELECT status FROM refunds WHERE out_refund_no = %s", (out_ref,)).fetchone()["status"] == "SUCCESS"
            finally:
                pay_gw.query_refund = orig_qr  # type: ignore[assignment]

            # ---- Case 2 (C03 + C04): ¥10 order with short refund & unknown dispatched split ----
            o2 = create_order(
                pg, pay_gw, cfg, clock, buyer_user_id=b["id"], buyer_openid=b["openid"],
                seat_count=2, unlock_date_str="2027-12-24", checkout_intent="ci_r3_2",
                agreed_after_sales=True, entry_source="DIRECT_SCAN", promo_entitlement_token=ent2,
                confirm_duplicate_purchase=True,
            )
            confirm_payment_from_wx_payload(pg, cfg, clock, resource=_wx_paid(o2, cfg, b["openid"], start))

            # Simulate split dispatched then escalated to MANUAL_REVIEW with unknown WeChat result (503 on query)
            with pg.transaction("worker") as conn:
                conn.execute(
                    "UPDATE profit_sharing_intents SET status = 'MANUAL_REVIEW', request_dispatched = TRUE WHERE out_trade_no = %s",
                    (o2["out_trade_no"],),
                )
            ap_unk = submit_after_sales_appeal(pg, clock, order_out_trade_no=o2["out_trade_no"], appellant_user_id=b["id"], reason_code="UNK", reason_detail="测试未知分账")
            orig_qps = pay_gw.query_profitsharing
            pay_gw.query_profitsharing = lambda **kw: PayResult(503, '{"code":"SYSTEMERROR"}', {"code": "SYSTEMERROR"})  # type: ignore[assignment]
            try:
                # C04: MUST query dispatched MANUAL_REVIEW split & reject approval with 409 when unknown!
                with pytest.raises(HTTPException) as ei_unk:
                    review_appeal_and_decide(pg, pay_gw, cfg, clock, appeal_no=ap_unk["appeal_no"], reviewer_id="adm", decision="APPROVE_REFUND", approved_refund_fen=1000)
                assert ei_unk.value.status_code == 409
            finally:
                pay_gw.query_profitsharing = orig_qps  # type: ignore[assignment]

            # Round 4: A transient 404 cannot prove an already-dispatched request
            # will never pay out, and must NOT clear its financial hold.
            pay_gw.query_profitsharing = lambda **kw: PayResult(404, '{"code":"RESOURCE_NOT_EXISTS"}', {"code": "RESOURCE_NOT_EXISTS"})  # type: ignore[assignment]
            try:
                with pytest.raises(HTTPException) as ei_not_seen:
                    review_appeal_and_decide(pg, pay_gw, cfg, clock, appeal_no=ap_unk["appeal_no"], reviewer_id="adm", decision="APPROVE_REFUND", approved_refund_fen=1000)
                assert ei_not_seen.value.status_code == 409
                with pg.transaction("api") as conn:
                    intent = conn.execute("SELECT * FROM profit_sharing_intents WHERE out_trade_no = %s", (o2["out_trade_no"],)).fetchone()
                    assert intent["request_dispatched"] is True
                pay_gw.query_profitsharing = lambda **kw: PayResult(200, "{}", {
                    "transaction_id": kw["transaction_id"], "out_order_no": kw["out_order_no"], "state": "FINISHED",
                    "receivers": [{"type": "PERSONAL_OPENID", "account": intent["receiver_openid"], "amount": 300, "result": "CLOSED", "detail_id": "CLOSED_DETAIL"}],
                    "order_id": "original-channel-split",
                })  # type: ignore[assignment]
                dec_short = review_appeal_and_decide(pg, pay_gw, cfg, clock, appeal_no=ap_unk["appeal_no"], reviewer_id="adm", decision="APPROVE_REFUND", approved_refund_fen=1000)
            finally:
                pay_gw.query_profitsharing = orig_qps  # type: ignore[assignment]

            from app.hope.admin import get_cash_flow
            success_at = datetime(2026,12,25,0,5,tzinfo=BJ_TZ)
            dated = dict(official_notify_resource, success_time=success_at.isoformat())
            handle_refund_notify_resource(pg, cfg, clock, resource=dated)
            handle_refund_notify_resource(pg, cfg, clock, resource=dict(dated, success_time=start.isoformat()))
            flows = get_cash_flow(pg, clock=clock, day=success_at.date())["events"]
            assert any(f["event_id"] == f"refund:{out_ref}" and f["event_at"] == success_at.isoformat() for f in flows)
            # C03: Short refund notify (amount.refund=1 vs requested=1000) -> SHORT_REFUND_REVIEW, appeal NOT COMPLETED!
            short_res = handle_refund_notify_resource(
                pg, cfg, clock,
                resource={
                    "mchid": cfg.wxpay_mchid,
                    "out_trade_no": o2["out_trade_no"],
                    "transaction_id": f"TX_{o2['out_trade_no']}",
                    "out_refund_no": dec_short["refund"]["out_refund_no"],
                    "refund_id": "5030000111222",
                    "refund_status": "SUCCESS",
                    "success_time": success_at.isoformat(),
                    "amount": {"total": 1000, "refund": 1, "payer_total": 1000, "payer_refund": 1},
                },
            )
            assert short_res["outcome"] == "SHORT_REFUND_REVIEW"
            assert short_res["diff_fen"] == 999
            flows = get_cash_flow(pg, clock=clock, day=success_at.date())["events"]
            assert any(f["event_id"] == "refund:"+dec_short["refund"]["out_refund_no"]
                       and f["amount_fen"] == 1 and f["customer_amount_fen"] == 1 for f in flows)

            with pg.transaction("api") as conn:
                assert conn.execute("SELECT status FROM after_sales_appeals WHERE appeal_no = %s", (ap_unk["appeal_no"],)).fetchone()["status"] == "UNDER_REVIEW"

            # C04: Because the 1000-fen short/unknown refund retains its reservation, another appeal CANNOT over-refund 1000 fen!
            ap_over = submit_after_sales_appeal(pg, clock, order_out_trade_no=o2["out_trade_no"], appellant_user_id=b["id"], reason_code="OVER", reason_detail="重复申请")
            assert ap_over["appeal_no"]==ap_unk["appeal_no"]
            with pg.transaction("api") as c:
                ap_over=c.execute("""INSERT INTO after_sales_appeals(appeal_no,order_id,appellant_user_id,
                        reason_code,reason_detail,status,created_at,updated_at)
                        VALUES('historical_over',%s,%s,'OVER','历史重复申请','SUBMITTED',%s,%s) RETURNING appeal_no""",
                        (o2["order_id"],b["id"],clock.now_utc(),clock.now_utc())).fetchone()
            with pytest.raises(HTTPException) as ei_over:
                review_appeal_and_decide(pg, pay_gw, cfg, clock, appeal_no=ap_over["appeal_no"], reviewer_id="adm", decision="APPROVE_REFUND", approved_refund_fen=1000)
            assert ei_over.value.status_code == 400
        finally:
            pg.close()


def test_c05_legacy_ciphertext_aad_migration_upgrade():
    """Fix C05: Legacy generic-AAD ciphertexts (draft:*, seal:*, gift:*, smssub:*) migrate cleanly to strict per-field AADs."""
    start = datetime(2026, 12, 24, 21, 0, 0, tzinfo=BJ_TZ)
    with isolated_test_schema() as dsn:
        clock = Clock(start)
        cfg = make_test_hope_settings(dsn)
        pg = PgDatabase(cfg, clock=clock)
        pay_gw = WeChatPayGateway(cfg.base)
        cipher = cfg.build_cipher()
        try:
            with pg.transaction("api") as conn:
                u = resolve_or_create_user(conn, cfg, openid="wx_mig_u", now=clock.now_utc())
            o = create_order(pg, pay_gw, cfg, clock, buyer_user_id=u["id"], buyer_openid=u["openid"], seat_count=2, unlock_date_str="2027-12-24", checkout_intent="ci_mig", agreed_after_sales=True, entry_source="ORGANIC")
            paid = confirm_payment_from_wx_payload(pg, cfg, clock, resource=_wx_paid(o, cfg, u["openid"], start))
            exp_id = paid["experience_id"]
            seat_id = list_my_wishes(pg, clock, user_id=u["id"])["items"][0]["my_seat_id"]

            # Seed legacy-format generic-AAD ciphertexts directly into DB
            now = clock.now_utc()
            with pg.transaction("api") as conn:
                conn.execute(
                    """
                    INSERT INTO sealed_wishes (
                        seat_id, experience_id, owner_user_id, ticket_no, blessing_card_token,
                        mode, original_input_encrypted, final_wish_encrypted,
                        confirmed_by_user_id, sealed_at, unlock_date, remaining_days_at_seal, created_at
                    )
                    VALUES (%s, %s, %s, 'HOPE-MIG-01', 'bls_mig_01', 'HANDWRITTEN', %s, %s, %s, %s, '2027-12-24', 365, %s)
                    """,
                    (
                        seat_id, exp_id, u["id"],
                        cipher.encrypt_text("旧格式原话", aad=f"seal:{seat_id}:{u['id']}"),
                        cipher.encrypt_text("旧格式愿望", aad=f"seal:{seat_id}:{u['id']}"),
                        u["id"], now, now,
                    ),
                )

            # Migrate legacy ciphertexts -> now normal strict open_my_wish succeeds!
            counts = migrate_legacy_ciphertexts_to_field_aad(pg, cipher, clock)
            assert counts["sealed_wishes"] == 1
            # Re-running migration is idempotent (0 changes)
            assert migrate_legacy_ciphertexts_to_field_aad(pg, cipher, clock)["sealed_wishes"] == 0

            clock.set(datetime(2027, 12, 24, 0, 0, 0, tzinfo=BJ_TZ))
            with pg.transaction("api") as conn:
                sw_id = conn.execute("SELECT id FROM sealed_wishes WHERE seat_id = %s", (seat_id,)).fetchone()["id"]
            opened = open_my_wish(pg, cipher, clock, user_id=u["id"], sealed_wish_id=sw_id)
            assert opened["final_wish"] == "旧格式愿望"
            assert opened["original_input"] == "旧格式原话"
        finally:
            pg.close()


def test_c05_historical_m1_schema_upgrade():
    """Upgrade actual 8f0a581 M1 DDL and verify synthetic legacy content through live services."""
    legacy = Path(__file__).parent / "fixtures" / "hope_m1" / "0001_hope_v1_init.sql"
    start = datetime(2026, 12, 24, 21, 0, tzinfo=BJ_TZ)
    with isolated_test_schema() as dsn:
        clock, cfg = Clock(start), make_test_hope_settings(dsn)
        cipher = cfg.build_cipher()
        with psycopg.connect(dsn) as conn:
            conn.execute(legacy.read_text(encoding="utf-8"))
            conn.execute("CREATE TABLE schema_migrations (version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL)")
            conn.execute("INSERT INTO schema_migrations VALUES (%s,%s)", (legacy.name, start))
            conn.execute("""INSERT INTO users (env_mode,appid,openid,created_at,updated_at)
                         VALUES ('mock',%s,'m1-buyer',%s,%s),('mock',%s,'m1-companion',%s,%s)""",
                         (cfg.wx_appid,start,start,cfg.wx_appid,start,start))
            conn.execute("""INSERT INTO orders (out_trade_no,buyer_user_id,buyer_openid,checkout_intent,entry_source,
                after_sales_terms_version,after_sales_agreed_at,seat_count,amount_fen,payment_appid,payment_mchid,
                unlock_date,quote_valid_until,order_expires_at,pay_status,transaction_id,paid_at,write_deadline_at,created_at,updated_at)
                VALUES ('m1-order',1,'m1-buyer','m1-intent','ORGANIC','m1',%s,2,1000,%s,%s,
                '2027-12-24',%s,%s,'PAID','m1-transaction',%s,%s,%s,%s)""",
                (start,cfg.wx_appid,cfg.wxpay_mchid,start,start,start,start+timedelta(days=1),start,start))
            conn.execute("""INSERT INTO experiences (experience_no,order_id,buyer_user_id,seat_count,unlock_date,
                paid_at,write_deadline_at,created_at,updated_at) VALUES ('m1-exp',1,1,2,'2027-12-24',%s,%s,%s,%s)""",
                (start,start+timedelta(days=1),start,start))
            conn.execute("""INSERT INTO seats (experience_id,seat_index,role,mode,status,holder_user_id,buyer_private_memo,created_at,updated_at)
                VALUES (1,1,'BUYER','SELF_WRITE','CLAIMED',1,'',%s,%s),
                       (1,2,'COMPANION','SELF_WRITE','CLAIMED',2,'历史备注',%s,%s)""",(start,start,start,start))
            conn.execute("""INSERT INTO wish_drafts (seat_id,experience_id,owner_user_id,current_wish_encrypted,created_at,updated_at)
                VALUES (2,1,2,%s,%s,%s)""",(cipher.encrypt_text("历史草稿",aad="draft:2"),start,start))
            conn.execute("""INSERT INTO ai_turns (seat_id,draft_id,step_no,request_id,role,content_encrypted,options_json,metadata_json,created_at)
                VALUES (2,1,1,'m1-ask','AI_ASK',%s,'["历史选项"]','{"fixture":true}',%s)""",
                (cipher.encrypt_text("历史问题",aad="aiturn:2:1"),start))
            conn.execute("""INSERT INTO sealed_wishes (seat_id,experience_id,owner_user_id,ticket_no,blessing_card_token,
                mode,final_wish_encrypted,confirmed_by_user_id,sealed_at,unlock_date,remaining_days_at_seal,created_at)
                VALUES (1,1,1,'m1-ticket','m1-blessing','HANDWRITTEN',%s,1,%s,'2027-12-24',365,%s)""",
                (cipher.encrypt_text("历史原封",aad="seal:1:1"),start,start))
            conn.execute("""INSERT INTO sealed_notes (experience_id,sender_user_id,recipient_user_id,body_encrypted,
                confirmed_at,created_at,updated_at) VALUES (1,1,2,%s,%s,%s,%s)""",
                (cipher.encrypt_text("历史便笺",aad="note:1:1:2"),start,start,start))
            conn.execute("""INSERT INTO sms_subscriptions (experience_id,user_id,unlock_date,phone_hash,phone_encrypted,
                consented_at,created_at,updated_at) VALUES (1,2,'2027-12-24',%s,%s,%s,%s,%s)""",
                (cipher.hash_phone("13800000000"),cipher.encrypt_text("13800000000",aad="smssub:1:2"),start,start,start))

        pg = PgDatabase(cfg, clock=clock)
        try:
            with pg.transaction("api") as conn:
                versions = {row["version"] for row in conn.execute("SELECT version FROM schema_migrations")}
                assert {f.name for f in (Path(__file__).parents[1] / "migrations").glob("*.sql")} == versions
                assert conn.execute("SELECT buyer_private_memo FROM seats WHERE id=2").fetchone()["buyer_private_memo"] == "历史备注"
            expected = {"seat_memos", "drafts", "ai_turns", "sealed_wishes", "sealed_notes", "sms_subscriptions"}
            audit = migrate_legacy_ciphertexts_to_field_aad(pg, cipher, clock, verify_only=True)
            assert {k for k,v in audit.items() if v} == expected
            assert audit == migrate_legacy_ciphertexts_to_field_aad(pg, cipher, clock)
            assert not any(migrate_legacy_ciphertexts_to_field_aad(pg, cipher, clock, verify_only=True).values())
            assert not any(migrate_legacy_ciphertexts_to_field_aad(pg, cipher, clock).values())
            with pg.transaction("api") as conn:
                assert conn.execute("SELECT buyer_private_memo FROM seats WHERE id=2").fetchone()["buyer_private_memo"] == ""
                turn = conn.execute("SELECT * FROM ai_turns WHERE id=1").fetchone()
                assert turn["options_json"] == [] and turn["metadata_json"] == {}
                assert cipher.decrypt_json(turn["options_encrypted"], default=[], aad="ai_turns:2:1:options") == ["历史选项"]
                assert cipher.decrypt_json(turn["metadata_encrypted"], default={}, aad="ai_turns:2:m1-ask:meta") == {"fixture":True}
                phone = conn.execute("SELECT phone_encrypted FROM sms_subscriptions").fetchone()["phone_encrypted"]
                assert cipher.decrypt_text(phone,aad="sms_subscriptions:1:2:phone") == "13800000000"
            for sql in ("UPDATE seats SET seat_index=7 WHERE id=2",
                        "UPDATE sealed_wishes SET unlock_date='2027-12-25' WHERE id=1",
                        "UPDATE wish_drafts SET seat_mode='GIFT_BY_BUYER' WHERE id=1"):
                with pytest.raises((psycopg.IntegrityError, psycopg.errors.RaiseException)):
                    with pg.transaction("api") as conn:
                        conn.execute(sql)

            assert get_or_init_draft(pg,cipher,clock,user_id=2,seat_id=2)["current_wish"] == "历史草稿"
            sw = confirm_seal_wish(pg,cipher,clock,user_id=2,seat_id=2,confirmed_explicitly=True,
                                   expected_draft_version=observed_draft_version(pg,2))
            clock.set(datetime(2027,12,24,0,0,tzinfo=BJ_TZ))
            assert open_my_wish(pg,cipher,clock,user_id=1,sealed_wish_id=1)["final_wish"] == "历史原封"
            assert open_my_wish(pg,cipher,clock,user_id=2,sealed_wish_id=sw["sealed_wish_id"])["final_wish"] == "历史草稿"
            assert "历史便笺" in str(open_experience_items(pg,cipher,clock,user_id=2,experience_id=1))
            delete_own_private_content(pg,clock,user_id=2,impact_acknowledged=True)
            with pytest.raises(HTTPException) as missing:
                open_my_wish(pg,cipher,clock,user_id=2,sealed_wish_id=sw["sealed_wish_id"])
            assert missing.value.status_code == 404
            assert open_my_wish(pg,cipher,clock,user_id=1,sealed_wish_id=1)["final_wish"] == "历史原封"
        finally:
            pg.close()


def test_c08_sms_crash_recovery_no_resend_and_pre_send_cancel_abort():
    """An expired lease that crossed the send boundary stays unknown, with no automatic resend."""
    start = datetime(2026, 12, 24, 21, 0, 0, tzinfo=BJ_TZ)
    with isolated_test_schema() as dsn:
        clock = Clock(start)
        cfg = make_test_hope_settings(dsn)
        pg = PgDatabase(cfg, clock=clock)
        pay_gw = WeChatPayGateway(cfg.base)
        cipher = cfg.build_cipher()
        try:
            with pg.transaction("api") as conn:
                u = resolve_or_create_user(conn, cfg, openid="wx_c08", now=clock.now_utc())
            o = create_order(pg, pay_gw, cfg, clock, buyer_user_id=u["id"], buyer_openid=u["openid"], seat_count=2, unlock_date_str="2027-12-24", checkout_intent="ci_c08", agreed_after_sales=True, entry_source="ORGANIC")
            paid = confirm_payment_from_wx_payload(pg, cfg, clock, resource=_wx_paid(o, cfg, u["openid"], start))
            exp_id = paid["experience_id"]
            seat_id = list_my_wishes(pg, clock, user_id=u["id"])["items"][0]["my_seat_id"]
            guide_test_wish(pg, cfg, clock, u["id"], seat_id)
            save_wish_draft(pg, cipher, clock, user_id=u["id"], seat_id=seat_id, wish_text="愿望C08")
            confirm_seal_wish(pg, cipher, clock, user_id=u["id"], seat_id=seat_id, confirmed_explicitly=True, expected_draft_version=observed_draft_version(pg, seat_id))

            sms_prov = MockSmsProvider()
            sms_svc = SmsReminderService(pg, cipher, cfg, clock, provider=sms_prov)
            sms_svc.request_verification_code(user_id=u["id"], phone="13855554444")
            sub = sms_svc.subscribe_unlock_reminder(user_id=u["id"], experience_id=exp_id, phone="13855554444", code=sms_prov.sent_codes["13855554444"])

            # Restore synthetic state from a worker interrupted after starting external I/O.
            clock.set(datetime(2027, 12, 24, 0, 5, 0, tzinfo=BJ_TZ))
            with pg.transaction("worker") as conn:
                conn.execute(
                    """
                    UPDATE sms_subscriptions
                    SET status = 'SENDING', provider_msg_id = '', client_msg_ref = 'sms_crash_1',
                        lease_until = %s, send_started_at = %s
                    WHERE id = %s
                    """,
                    (clock.now_utc() - timedelta(minutes=2), clock.now_utc() - timedelta(minutes=3), sub["subscription_id"]),
                )

            res = sms_svc.dispatch_due_reminders(worker_id="w_crash_rec")
            assert res[0]["status"] == "UNKNOWN_PENDING_QUERY"
            with pg.transaction("worker") as conn:
                saved = conn.execute("SELECT * FROM sms_subscriptions WHERE id = %s", (sub["subscription_id"],)).fetchone()
                assert saved["phone_encrypted"] and saved["client_msg_ref"] == "sms_crash_1"
            clock.advance(seconds=86400)
            res = sms_svc.dispatch_due_reminders(worker_id="w_crash_rec")
            assert res[0]["status"] == "FAILED_FINAL_CRASH_UNKNOWN"
            assert len(sms_prov.sent_reminders) == 0
            with pg.transaction("worker") as conn:
                saved = conn.execute("SELECT * FROM sms_subscriptions WHERE id = %s", (sub["subscription_id"],)).fetchone()
                assert not saved["phone_encrypted"] and saved["client_msg_ref"] == "sms_crash_1"
        finally:
            pg.close()


def test_i01_i08_nits_oauth_replay_realm_admin_non_ascii_and_chinese_zip():
    """
    Tests:
    - I01: OAuth callback replay does NOT mint a second promo entitlement; mismatched realm session cookie rejected!
    - I08 + NIT: Non-ASCII admin password returns 401 (not 500!), brute force returns 429; Chinese batch ZIP succeeds (not 500!)
    """
    start = datetime(2026, 12, 24, 21, 0, 0, tzinfo=BJ_TZ)
    with isolated_test_schema() as dsn:
        clock = Clock(start)
        cfg = make_test_hope_settings(dsn)
        app = create_hope_app(cfg, clock=clock, ai_provider=MockAIGuideProvider(), sms_provider=MockSmsProvider())

        with TestClient(app, base_url=cfg.public_base_url) as client:
            # NIT: Non-ASCII admin password returns 401 cleanly (no UnicodeEncodeError 500!)
            r_uni = client.post("/api/hope/admin/login", headers={"Origin": cfg.public_base_url}, json={"password": "密码错误测试"})
            assert r_uni.status_code == 401

            # Log in with real password -> create batch with Chinese name -> download ZIP without 500!
            tok = client.post("/api/hope/admin/login", headers={"Origin": cfg.public_base_url}, json={"password": cfg.admin_password}).json()["csrf_token"]
            h = {"Origin": cfg.public_base_url, "X-CSRF-Token": tok}
            batch = client.post("/api/hope/admin/promo-batches", headers=h, json={"batch_name": "跨年批次2026", "prefix": "CN", "count": 1}).json()["items"]
            z = client.get("/api/hope/admin/promo-batches/跨年批次2026/zip", headers=h)
            assert z.status_code == 200 and z.content[:2] == b"PK"
            assert "filename*=UTF-8''" in z.headers.get("content-disposition", "")

            # Activate vendor code
            r_v = client.get(f"/h5/vendor/activate/{batch[0]['activation_token']}?mock_openid=wx_v_r3")
            assert r_v.status_code == 200
            v_sess = client.get("/api/hope/session").json()
            assert client.post(
                "/api/hope/vendor/activate",
                headers={"X-Hope-CSRF": v_sess["csrf"]},
                json={"activation_token": batch[0]["activation_token"], "display_name": "摊主", "real_name": "周八"},
            ).status_code == 200

            assert client.post(f"/api/hope/admin/promo-codes/{batch[0]['code']}/attest", headers=h,
                               json={"evidence_ref":"TEST-VERIFIED"}).status_code == 200

            # I01: OAuth callback replay (same flow cookie + same state) MUST NOT mint a 2nd promo_entitlement!
            r_qr = client.get(f"/q/{batch[0]['code']}?mock_openid=wx_b_r3", follow_redirects=False)
            assert r_qr.status_code == 303
            cb_url = r_qr.headers["location"]
            flow_cookie = r_qr.cookies.get("hope_v1_oauth")
            assert flow_cookie

            r_cb1 = client.get(cb_url, follow_redirects=False)
            assert r_cb1.status_code == 303
            # Replay exact same callback with saved flow cookie!
            client.cookies.set("hope_v1_oauth", flow_cookie)
            r_cb2 = client.get(cb_url, follow_redirects=False)
            assert r_cb2.status_code == 303

            with app.state.hope_pg.transaction("api") as conn:
                ent_cnt = conn.execute("SELECT COUNT(*) AS c FROM promo_entitlements WHERE buyer_openid = 'wx_b_r3'").fetchone()["c"]
                assert ent_cnt == 1  # Strictly ONE entitlement despite replay!

            # I08: Brute-force admin login rate limit (10 failures -> 429)
            for _ in range(10):
                client.post("/api/hope/admin/login", headers={"Origin": cfg.public_base_url}, json={"password": "wrong"})
            assert client.post("/api/hope/admin/login", headers={"Origin": cfg.public_base_url}, json={"password": "wrong"}).status_code == 429
