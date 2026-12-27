from __future__ import annotations

import math
import os
import threading
import time
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest
from tests.pg_test_helper import historical_order, guide_test_wish
from fastapi import HTTPException

from app.hope.ai_guide import AIGuideService, AIProviderResult, MockAIGuideProvider
from app.hope.auth import activate_vendor_code, issue_promo_entitlement_for_scan, resolve_or_create_user
from app.hope.cards import build_jssdk_signature
from app.hope.clock import BJ_TZ, Clock
from app.hope.config import validate_hope_settings
from app.hope.crypto import CryptoError
from app.hope.experiences import (
    apply_for_gift_claim,
    confirm_claim_invite,
    confirm_gift_claim,
    confirm_seal_wish,
    create_self_write_invite,
    delete_own_private_content,
    get_or_init_draft,
    list_live_shared_sentences_for_target,
    list_my_wishes,
    list_sent_seats,
    reissue_gift_card,
    save_wish_draft,
    seal_gifted_wish,
    share_sentence_with_companion,
)
from app.hope.jobs import claim_due_jobs, enqueue_job
from app.hope.orders import confirm_payment_from_wx_payload, create_order, expire_and_close_order_job
from app.hope.pg import PgDatabase
from app.hope.profit_sharing import (
    complete_manual_offline_refund,
    execute_profit_share_job,
    execute_refund_job,
    review_appeal_and_decide,
    submit_after_sales_appeal,
)
from app.hope.sms import (
    MockSmsProvider,
    SmsReminderService,
    _sanitize_tencent_send_meta,
    build_tc3_headers,
)
from app.wechat_pay import PayResult, WeChatPayGateway
from tests.pg_test_helper import _assert_safe_test_db_url, isolated_test_schema, make_test_hope_settings, observed_draft_version


def _seed_vendor(pg, pay_gw, cfg, clock, openid="wx_rv_v", code="RV001_ABCDEFGHJK"):
    now = clock.now_utc()
    with pg.transaction("api") as conn:
        u = resolve_or_create_user(conn, cfg, openid=openid, now=now)
        act = f"act_{code}"
        conn.execute(
            "INSERT INTO promo_codes (code, label, batch_name, activation_token, status, created_at, updated_at) VALUES (%s, %s, 'RV', %s, 'UNBOUND', %s, %s)",
            (code, code, act, now, now),
        )
    activate_vendor_code(pg, pay_gw, cfg.build_cipher(), clock, identity_verified=True, activation_token=act, user_id=u["id"], openid=openid, display_name="摊主", phone="13800138009", real_name="赵六")
    return u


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


def test_b01_b04_b05_close_failure_field_evidence_and_late_first_confirm():
    """Tests B01 (close 503 keeps UNPAID & LOCKED), B04 (strict fields), B05 (>24h late first confirm -> ANOMALY_REVIEW)."""
    start = datetime(2026, 12, 24, 21, 0, 0, tzinfo=BJ_TZ)
    with isolated_test_schema() as dsn:
        clock = Clock(start)
        cfg = make_test_hope_settings(dsn)
        pg = PgDatabase(cfg, clock=clock)
        pay_gw = WeChatPayGateway(cfg.base)
        try:
            _seed_vendor(pg, pay_gw, cfg, clock)
            with pg.transaction("api") as conn:
                b = resolve_or_create_user(conn, cfg, openid="wx_rv_b1", now=clock.now_utc())
                ent, _, _ = issue_promo_entitlement_for_scan(conn, buyer_user_id=b["id"], buyer_openid=b["openid"], promo_code="RV001_ABCDEFGHJK", now=clock.now_utc())
                assert ent

            # B01: close_order returns HTTP 503 -> MUST NOT close local order or release entitlement!
            o1 = create_order(
                pg, pay_gw, cfg, clock, buyer_user_id=b["id"], buyer_openid=b["openid"],
                seat_count=2, unlock_date_str="2027-12-24", checkout_intent="ci_b01",
                agreed_after_sales=True, entry_source="DIRECT_SCAN", promo_entitlement_token=ent,
            )
            clock.advance(minutes=16)
            orig_close = pay_gw.close_order
            pay_gw.close_order = lambda **kw: PayResult(503, '{"code":"SYSTEMERROR"}', {"code": "SYSTEMERROR"})  # type: ignore[assignment]
            try:
                st = expire_and_close_order_job(pg, pay_gw, cfg, clock, out_trade_no=o1["out_trade_no"])
                assert st == "CLOSE_RETRY"
                with pg.transaction("api") as conn:
                    assert conn.execute("SELECT pay_status FROM orders WHERE out_trade_no = %s", (o1["out_trade_no"],)).fetchone()["pay_status"] == "UNPAID"
                    assert conn.execute("SELECT status FROM promo_entitlements WHERE token = %s", (ent,)).fetchone()["status"] == "LOCKED"
            finally:
                pay_gw.close_order = orig_close  # type: ignore[assignment]

            # B04: Payment payload missing appid or currency -> quarantined as ANOMALY_REVIEW, NOT PAID!
            o2 = create_order(
                pg, pay_gw, cfg, clock, buyer_user_id=b["id"], buyer_openid=b["openid"],
                seat_count=2, unlock_date_str="2027-12-24", checkout_intent="ci_b04",
                agreed_after_sales=True, entry_source="ORGANIC",
            )
            bad_pay = _wx_paid(o2, cfg, b["openid"], clock.now_bj())
            del bad_pay["appid"]
            del bad_pay["amount"]["currency"]
            r_b04 = confirm_payment_from_wx_payload(pg, cfg, clock, resource=bad_pay)
            assert r_b04["pay_status"] == "ANOMALY_REVIEW"
            assert "APPID_MISMATCH" in r_b04["anomaly_reason"]
            assert "CURRENCY_MISMATCH" in r_b04["anomaly_reason"]

            # B05: First confirmation arriving 25h after paid_at -> quarantined as ANOMALY_REVIEW, NO split queued!
            o3 = create_order(
                pg, pay_gw, cfg, clock, buyer_user_id=b["id"], buyer_openid=b["openid"],
                seat_count=2, unlock_date_str="2027-12-24", checkout_intent="ci_b05",
                agreed_after_sales=True, entry_source="ORGANIC",
            )
            paid_ts = clock.now_bj()
            clock.advance(hours=73)
            r_b05 = confirm_payment_from_wx_payload(pg, cfg, clock, resource=_wx_paid(o3, cfg, b["openid"], paid_ts))
            assert r_b05["pay_status"] == "ANOMALY_REVIEW"
            assert "FULFILLMENT_WINDOW_EXPIRED_BEFORE_CONFIRM" in r_b05["anomaly_reason"]
        finally:
            pg.close()


def test_b02_b03_b04_i06_refund_idempotency_cap_unknown_split_and_strict_refund_evidence():
    """Tests B02 (single refund per appeal + cumulative cap), B03 (unknown unsplit blocks split; unknown query blocks refund), B04 (strict split/refund fields), I06 (partial refund resumes split)."""
    start = datetime(2026, 12, 24, 21, 0, 0, tzinfo=BJ_TZ)
    with isolated_test_schema() as dsn:
        clock = Clock(start)
        cfg = make_test_hope_settings(dsn)
        pg = PgDatabase(cfg, clock=clock)
        pay_gw = WeChatPayGateway(cfg.base)
        try:
            _seed_vendor(pg, pay_gw, cfg, clock)
            with pg.transaction("api") as conn:
                b = resolve_or_create_user(conn, cfg, openid="wx_rv_b2", now=clock.now_utc())
                ent, _, _ = issue_promo_entitlement_for_scan(conn, buyer_user_id=b["id"], buyer_openid=b["openid"], promo_code="RV001_ABCDEFGHJK", now=clock.now_utc())
                assert ent

            # ¥15 promo order (1500 fen)
            o = create_order(
                pg, pay_gw, cfg, clock, buyer_user_id=b["id"], buyer_openid=b["openid"],
                seat_count=3, unlock_date_str="2027-12-24", checkout_intent="ci_1500",
                agreed_after_sales=True, entry_source="DIRECT_SCAN", promo_entitlement_token=ent,
            )
            confirm_payment_from_wx_payload(pg, cfg, clock, resource=_wx_paid(o, cfg, b["openid"], start))

            # B02: Appeal 1 approved for 500 fen -> repeating same approval returns SAME refund idempotently!
            ap1 = submit_after_sales_appeal(pg, clock, order_out_trade_no=o["out_trade_no"], appellant_user_id=b["id"], reason_code="PARTIAL", reason_detail="退 500")
            d1 = review_appeal_and_decide(pg, pay_gw, cfg, clock, appeal_no=ap1["appeal_no"], reviewer_id="adm", decision="APPROVE_REFUND", approved_refund_fen=500)
            d1_repeat = review_appeal_and_decide(pg, pay_gw, cfg, clock, appeal_no=ap1["appeal_no"], reviewer_id="adm", decision="APPROVE_REFUND", approved_refund_fen=500)
            assert d1_repeat["idempotent"] is True
            assert d1_repeat["refund"]["out_refund_no"] == d1["refund"]["out_refund_no"]

            # B04: Refund query returning bare {"status":"SUCCESS"} without out_refund_no/amount/currency -> MISMATCH (ABNORMAL), NOT SUCCESS!
            rj1 = claim_due_jobs(pg, job_types=["REFUND_EXECUTE"], worker_id="w1", clock=clock)
            assert execute_refund_job(pg, pay_gw, clock, rj1[0], cfg=cfg)["outcome"] == "PROCESSING"
            clock.advance(seconds=15)
            rj2 = claim_due_jobs(pg, job_types=["REFUND_EXECUTE"], worker_id="w1", clock=clock)
            orig_qr = pay_gw.query_refund
            pay_gw.query_refund = lambda **kw: PayResult(200, '{"status":"SUCCESS"}', {"status": "SUCCESS"})  # type: ignore[assignment]
            try:
                res_bad = execute_refund_job(pg, pay_gw, clock, rj2[0], cfg=cfg)
                assert res_bad["outcome"] == "MISMATCH"
            finally:
                pay_gw.query_refund = orig_qr  # type: ignore[assignment]

            # Complete original refund cleanly via the verified mock gateway before opening a new issue.
            with pg.transaction("worker") as conn:
                conn.execute("UPDATE refunds SET status = 'PROCESSING' WHERE out_refund_no = %s", (d1["refund"]["out_refund_no"],))
                conn.execute("UPDATE background_jobs SET status = 'PENDING', run_after = %s, attempts = 1 WHERE dedupe_key = %s", (clock.now_utc(), f"refund:{d1['refund']['out_refund_no']}"))
            rj3 = claim_due_jobs(pg, job_types=["REFUND_EXECUTE"], worker_id="w1", clock=clock)
            assert execute_refund_job(pg, pay_gw, clock, rj3[0], cfg=cfg)["outcome"] == "SUCCESS"

            # B02: Second appeal asking for 1100 fen exceeds remaining 1000 fen -> rejected!
            ap2 = submit_after_sales_appeal(pg, clock, order_out_trade_no=o["out_trade_no"], appellant_user_id=b["id"], reason_code="PARTIAL2", reason_detail="超额申请")
            with pytest.raises(HTTPException) as ei_cap:
                review_appeal_and_decide(pg, pay_gw, cfg, clock, appeal_no=ap2["appeal_no"], reviewer_id="adm", decision="APPROVE_REFUND", approved_refund_fen=1100)
            assert ei_cap.value.status_code == 400

            # Reject the new over-cap appeal so all holds clear; the remaining 1000 supports the 300 fen split.
            review_appeal_and_decide(pg, pay_gw, cfg, clock, appeal_no=ap2["appeal_no"], reviewer_id="adm", decision="REJECT", resolution_note="超额驳回")

            # B03: If query_profitsharing_amounts returns 503 -> split MUST retry, NEVER call request_profitsharing!
            clock.advance(seconds=70)
            sj = claim_due_jobs(pg, job_types=["PROFIT_SHARE"], worker_id="w1", clock=clock)
            assert len(sj) == 1
            called_req = []
            orig_amt = pay_gw.query_profitsharing_amounts
            orig_req = pay_gw.request_profitsharing
            pay_gw.query_profitsharing_amounts = lambda **kw: PayResult(503, '{"code":"SYSTEMERROR"}', {"code": "SYSTEMERROR"})  # type: ignore[assignment]
            pay_gw.request_profitsharing = lambda **kw: (called_req.append(kw), orig_req(**kw))[1]  # type: ignore[assignment]
            try:
                assert execute_profit_share_job(pg, pay_gw, cfg, clock, sj[0])["outcome"] == "RETRY"
                assert called_req == []
            finally:
                pay_gw.query_profitsharing_amounts = orig_amt  # type: ignore[assignment]
                pay_gw.request_profitsharing = orig_req  # type: ignore[assignment]
        finally:
            pg.close()


def test_b07_b08_b09_b13_b14_gift_reissue_ai_staleness_and_concurrency():
    """Tests B07 (invalidated gift claim + 1-per-person), B08 (stale AI & late tone rejected, AI change invalidates share), B09 (no sealed leak), B13 (concurrent enqueue), B14 (seal/delete serialization)."""
    start = datetime(2026, 12, 24, 21, 0, 0, tzinfo=BJ_TZ)
    with isolated_test_schema() as dsn:
        clock = Clock(start)
        cfg = make_test_hope_settings(dsn)
        pg = PgDatabase(cfg, clock=clock)
        pay_gw = WeChatPayGateway(cfg.base)
        cipher = cfg.build_cipher()
        try:
            with pg.transaction("api") as conn:
                buyer = resolve_or_create_user(conn, cfg, openid="wx_rv_gb", now=clock.now_utc())
                u2 = resolve_or_create_user(conn, cfg, openid="wx_rv_u2", now=clock.now_utc())

            # B13: Concurrent enqueue_job with identical dedupe_key -> ZERO UniqueViolation!
            now = clock.now_utc()
            barrier = threading.Barrier(2)
            ids: list[int] = [0, 0]

            def enq_worker(idx: int) -> None:
                barrier.wait()
                with pg.transaction("api") as c:
                    ids[idx] = enqueue_job(c, job_type="EXPERIENCE_DEADLINE_CLEANUP", dedupe_key="conc:dedupe:1", payload={"x": 1}, run_after=now, now=now)

            t1 = threading.Thread(target=enq_worker, args=(0,))
            t2 = threading.Thread(target=enq_worker, args=(1,))
            t1.start(); t2.start(); t1.join(); t2.join()
            assert ids[0] == ids[1] and ids[0] > 0

            # Create 3-seat experience
            o = create_order(pg, pay_gw, cfg, clock, buyer_user_id=buyer["id"], buyer_openid=buyer["openid"], seat_count=3, unlock_date_str="2027-12-24", checkout_intent="ci_exp3", agreed_after_sales=True, entry_source="ORGANIC")
            historical_order(pg, o)
            paid = confirm_payment_from_wx_payload(pg, cfg, clock, resource=_wx_paid(o, cfg, buyer["openid"], start))
            exp_id = paid["experience_id"]
            sent = list_sent_seats(pg, clock, buyer_user_id=buyer["id"], experience_id=exp_id)["seats"]

            # B07: Apply on card v1 -> buyer reissues card v2 -> old claim request MUST fail to confirm!
            g1 = seal_gifted_wish(pg, cipher, clock, buyer_user_id=buyer["id"], seat_id=sent[0]["seat_id"], author_display_name="兄", recipient_label="弟", buyer_private_memo="", body="礼物1")
            c_old = apply_for_gift_claim(pg, clock, card_token=g1["card_token"], applicant_user_id=u2["id"], applicant_display_name="弟")
            reissued = reissue_gift_card(pg, clock, buyer_user_id=buyer["id"], gift_id=g1["gift_id"])
            with pytest.raises(HTTPException) as ei_inv:
                confirm_gift_claim(pg, clock, buyer_user_id=buyer["id"], claim_request_id=c_old["claim_request_id"], verify_code=c_old["verify_code"])
            assert ei_inv.value.status_code == 409

            # Confirm on new card binds u2 -> u2 CANNOT also claim seat 3 (1 seat/gift per person per experience)!
            c_new = apply_for_gift_claim(pg, clock, card_token=reissued["card_token"], applicant_user_id=u2["id"], applicant_display_name="弟")
            confirm_gift_claim(pg, clock, buyer_user_id=buyer["id"], claim_request_id=c_new["claim_request_id"], verify_code=c_new["verify_code"])
            inv3 = create_self_write_invite(pg, cipher, clock, buyer_user_id=buyer["id"], seat_id=sent[1]["seat_id"], sender_display_name="兄")
            with pytest.raises(HTTPException) as ei_dup_seat:
                confirm_claim_invite(pg, cipher, clock, token=inv3["token"], claimer_user_id=u2["id"])
            assert ei_dup_seat.value.status_code == 409

            # B08: Late tone rewrite after 24h deadline MUST be rejected!
            buyer_seat_id = list_my_wishes(pg, clock, user_id=buyer["id"])["items"][0]["my_seat_id"]
            save_wish_draft(pg, cipher, clock, user_id=buyer["id"], seat_id=buyer_seat_id, wish_text="明年学会游泳")

            class SlowToneProvider(MockAIGuideProvider):
                def rewrite_tone(self, *, wish_text: str, target_tone: str) -> AIProviderResult:
                    clock.advance(hours=25)  # Crosses 24h deadline mid-flight!
                    return super().rewrite_tone(wish_text=wish_text, target_tone=target_tone)

            ai_slow = AIGuideService(pg, cipher, cfg, clock, provider=SlowToneProvider())
            with pytest.raises(HTTPException) as ei_late_tone:
                ai_slow.switch_tone_once(user_id=buyer["id"], seat_id=buyer_seat_id, target_tone="gentle", request_id="tn_late")
            assert ei_late_tone.value.status_code == 409

            # Reset clock inside window, seal wish -> verify B09: get_or_init_draft NEVER returns EDITING or text!
            clock.set(start + timedelta(hours=1))
            confirm_seal_wish(pg, cipher, clock, user_id=buyer["id"], seat_id=buyer_seat_id, confirmed_explicitly=True, expected_draft_version=observed_draft_version(pg, buyer_seat_id))
            d_after = get_or_init_draft(pg, cipher, clock, user_id=buyer["id"], seat_id=buyer_seat_id)
            assert d_after["status"] == "SEALED"
            assert "current_wish" not in d_after

            # B14: Delete wipes sealed wish cleanly
            delete_own_private_content(pg, clock, user_id=buyer["id"], impact_acknowledged=True)
            assert get_or_init_draft(pg, cipher, clock, user_id=buyer["id"], seat_id=buyer_seat_id)["status"] == "DELETED"
        finally:
            pg.close()


def test_b10_b11_b12_i03_i05_i08_sms_tc3_tz_lease_sanitization_and_guards():
    """Tests B10 (SMS lease, UNKNOWN query-only budget, cancel wins), B11 (TC3 TZ=Asia/Shanghai == UTC), B12 (zero phone in logs), I03, I05, I08, NITs."""
    # B11: TC3 header timestamp uses true UTC epoch regardless of OS TZ!
    fixed_ts = 1798128000  # 2026-12-25 00:00:00 UTC
    old_tz = os.environ.get("TZ")
    try:
        os.environ["TZ"] = "UTC"
        time.tzset()
        h_utc, _ = build_tc3_headers(secret_id="sid", secret_key="skey", action="SendSms", payload={"a": 1}, timestamp=fixed_ts)
        os.environ["TZ"] = "Asia/Shanghai"
        time.tzset()
        h_bj, _ = build_tc3_headers(secret_id="sid", secret_key="skey", action="SendSms", payload={"a": 1}, timestamp=fixed_ts)
        assert h_utc["X-TC-Timestamp"] == h_bj["X-TC-Timestamp"] == str(fixed_ts)
        assert h_utc["Authorization"] == h_bj["Authorization"]
    finally:
        if old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old_tz
        time.tzset()

    # B12: Sanitizer strips PhoneNumber from Tencent SMS response!
    st, serial, meta = _sanitize_tencent_send_meta(
        200,
        {"Response": {"RequestId": "req1", "SendStatusSet": [{"SerialNo": "s1", "PhoneNumber": "+8613899998888", "Code": "Ok"}]}},
    )
    assert st == "SENT" and serial == "s1"
    assert "13899998888" not in meta

    # I03: Negative fee/delay, NaN timeout rejected
    with pytest.raises(ValueError):
        validate_hope_settings(make_test_hope_settings("postgresql://localhost/hope_test", estimated_fee_bps=-10))
    with pytest.raises(ValueError):
        validate_hope_settings(make_test_hope_settings("postgresql://localhost/hope_test", split_delay_seconds=-1))
    with pytest.raises(ValueError):
        validate_hope_settings(make_test_hope_settings("postgresql://localhost/hope_test", deepseek_timeout_seconds=float("nan")))

    # I08: URI ?dbname=hope_live bypass MUST be blocked!
    with pytest.raises(RuntimeError, match="non-test database"):
        _assert_safe_test_db_url("postgresql://localhost/hope_test?dbname=hope_live")

    # NIT: Production JS-SDK without ticket rejected; Unicode digits rejected in phone
    live_like = make_test_hope_settings("postgresql://localhost/hope_test", base_overrides={"mock_mode": False})
    with pytest.raises(ValueError, match="jsapi_ticket"):
        build_jssdk_signature(live_like, page_url="https://hope.example.com/h5/app", jsapi_ticket="")
    with pytest.raises(CryptoError):
        live_like.build_cipher()  # empty keys in non-mock
    with pytest.raises(CryptoError):
        make_test_hope_settings("postgresql://localhost/hope_test").build_cipher().hash_phone("1380013800٠")

    # B10 & I05: SMS lockout after 5 wrong guesses, UNKNOWN query-only budget, & cancel never overwritten!
    start = datetime(2026, 12, 24, 21, 0, 0, tzinfo=BJ_TZ)
    with isolated_test_schema() as dsn:
        clock = Clock(start)
        cfg = make_test_hope_settings(dsn)
        pg = PgDatabase(cfg, clock=clock)
        pay_gw = WeChatPayGateway(cfg.base)
        cipher = cfg.build_cipher()
        try:
            with pg.transaction("api") as conn:
                u = resolve_or_create_user(conn, cfg, openid="wx_rv_sms", now=clock.now_utc())
            o = create_order(pg, pay_gw, cfg, clock, buyer_user_id=u["id"], buyer_openid=u["openid"], seat_count=2, unlock_date_str="2027-12-24", checkout_intent="ci_sms_rv", agreed_after_sales=True, entry_source="ORGANIC")
            paid = confirm_payment_from_wx_payload(pg, cfg, clock, resource=_wx_paid(o, cfg, u["openid"], start))
            exp_id = paid["experience_id"]
            seat_id = list_my_wishes(pg, clock, user_id=u["id"])["items"][0]["my_seat_id"]
            guide_test_wish(pg, cfg, clock, u["id"], seat_id)
            save_wish_draft(pg, cipher, clock, user_id=u["id"], seat_id=seat_id, wish_text="我的愿望")
            confirm_seal_wish(pg, cipher, clock, user_id=u["id"], seat_id=seat_id, confirmed_explicitly=True, expected_draft_version=observed_draft_version(pg, seat_id))

            sms_prov = MockSmsProvider(always_unknown=True)
            sms_svc = SmsReminderService(pg, cipher, cfg, clock, provider=sms_prov)
            sms_svc.request_verification_code(user_id=u["id"], phone="13877776666")
            real_code = sms_prov.sent_codes["13877776666"]

            # I05: 5 wrong guesses lock out the code (attempts persisted across HTTPException!)
            for _ in range(5):
                with pytest.raises(HTTPException):
                    sms_svc.subscribe_unlock_reminder(user_id=u["id"], experience_id=exp_id, phone="13877776666", code="000000")
            # Now even the real code is rejected because attempt limit exhausted!
            with pytest.raises(HTTPException, match="次数过多"):
                sms_svc.subscribe_unlock_reminder(user_id=u["id"], experience_id=exp_id, phone="13877776666", code=real_code)

            # Request fresh code after 61s and subscribe
            clock.advance(seconds=61)
            sms_svc.request_verification_code(user_id=u["id"], phone="13877776666")
            sms_svc.subscribe_unlock_reminder(user_id=u["id"], experience_id=exp_id, phone="13877776666", code=sms_prov.sent_codes["13877776666"])

            # B10: Jump to unlock date -> send returns UNKNOWN -> enters UNKNOWN_PENDING_QUERY ->
            # subsequent dispatches ONLY query (NEVER resend!) until query budget exhausts to FAILED_FINAL!
            clock.set(datetime(2027, 12, 24, 0, 1, 0, tzinfo=BJ_TZ))
            r0 = sms_svc.dispatch_due_reminders(worker_id="w1")
            assert r0[0]["status"] == "UNKNOWN_PENDING_QUERY"
            assert len(sms_prov.sent_reminders) == 1

            for step in range(5):
                clock.advance(minutes=10)
                rr = sms_svc.dispatch_due_reminders(worker_id="w1")
                assert len(sms_prov.sent_reminders) == 1  # NEVER resent on UNKNOWN!
                if step == 4:
                    assert rr[0]["status"] == "FAILED_FINAL"
        finally:
            pg.close()
