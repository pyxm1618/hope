from __future__ import annotations

import os
from datetime import datetime
from typing import Any

from contextlib import contextmanager

import pytest
from fastapi import HTTPException

from app.hope.admin import (
    create_promo_batch,
    disable_promo_code,
    export_promo_batch_zip,
    get_daily_reconciliation,
    get_funnel_metrics,
    get_vendor_dashboard,
)
from app.hope.ai_guide import AIGuideService, MockAIGuideProvider, strip_pii
from app.hope.auth import activate_vendor_code, issue_promo_entitlement_for_scan, resolve_or_create_user
from app.hope.cards import build_jssdk_signature, render_commemorative_ticket_png, render_share_card_qr_png
from app.hope.clock import BJ_TZ, Clock
from app.hope.experiences import confirm_seal_wish, list_my_wishes, open_my_wish, save_wish_draft
from app.hope.orders import confirm_payment_from_wx_payload, create_order
from app.hope.pg import PgDatabase
from app.hope.sms import MockSmsProvider, SmsReminderService
from app.hope.worker import run_worker_cycle
from app.wechat_pay import WeChatPayGateway
from tests.pg_test_helper import isolated_test_schema, make_test_hope_settings, observed_draft_version


@contextmanager
def _setup(start_bj: datetime):
    with isolated_test_schema() as dsn:
        clock = Clock(start_bj)
        cfg = make_test_hope_settings(dsn)
        pg = PgDatabase(cfg, clock=clock)
        pay_gw = WeChatPayGateway(cfg.base)
        cipher = cfg.build_cipher()
        try:
            yield pg, pay_gw, cfg, cipher, clock
        finally:
            pg.close()


def _buy_paid(pg, pay_gw, cfg, clock, user: dict[str, Any], *, entry_source="ORGANIC", promo_ent="", intent="ci_m4") -> dict[str, Any]:
    o = create_order(
        pg, pay_gw, cfg, clock,
        buyer_user_id=user["id"], buyer_openid=user["openid"],
        seat_count=2, unlock_date_str="2027-12-24", checkout_intent=intent,
        agreed_after_sales=True, entry_source=entry_source, promo_entitlement_token=promo_ent,
    )
    return confirm_payment_from_wx_payload(
        pg, cfg, clock,
        resource={
            "appid": cfg.wx_appid,
            "mchid": cfg.wxpay_mchid,
            "out_trade_no": o["out_trade_no"],
            "transaction_id": f"TX_{o['out_trade_no']}",
            "trade_state": "SUCCESS",
            "payer": {"openid": user["openid"]},
            "amount": {"total": o["amount_fen"], "payer_total": o["amount_fen"], "currency": "CNY"},
            "success_time": clock.now_bj().replace(microsecond=0).isoformat(),
        },
    )


def test_ai_guided_flow_revisit_question_tone_switch_and_idempotency():
    start = datetime(2026, 12, 24, 21, 30, 0, tzinfo=BJ_TZ)
    with _setup(start) as (pg, pay_gw, cfg, cipher, clock):
        assert "[手机号已脱敏]" in strip_pii("联系我 13812345678 test@example.com")
        assert "[邮箱已脱敏]" in strip_pii("联系我 13812345678 test@example.com")

        with pg.transaction("api") as conn:
            user = resolve_or_create_user(conn, cfg, openid="wx_ai_u1", now=clock.now_utc())
        _buy_paid(pg, pay_gw, cfg, clock, user, intent="ci_ai_1")
        seat_id = list_my_wishes(pg, clock, user_id=user["id"])["items"][0]["my_seat_id"]

        provider = MockAIGuideProvider()
        ai = AIGuideService(pg, cipher, cfg, clock, provider=provider)

        # Turn 1 (initial input does NOT count as a follow-up) -> AI asks Q1
        r1 = ai.submit_turn(user_id=user["id"], seat_id=seat_id, request_id="req1", user_input="想换工作，也想有时间陪家人")
        assert r1["type"] == "ask"
        assert r1["followup_count"] == 1
        assert "周末" in r1["question"]

        # Duplicate request_id is strictly idempotent (does NOT re-call model!)
        calls_before = provider.call_count
        r1_dup = ai.submit_turn(user_id=user["id"], seat_id=seat_id, request_id="req1", user_input="想换工作，也想有时间陪家人")
        assert r1_dup["idempotent"] is True
        assert provider.call_count == calls_before

        # Turn 2: user answers Q1 -> Q2
        r2 = ai.submit_turn(
            user_id=user["id"], seat_id=seat_id, request_id="req2",
            user_input="能保住周末就不换了。我答应带妈妈去看海，已经因为加班改了两次",
        )
        assert r2["type"] == "ask"
        assert r2["followup_count"] == 2

        # Turn 3: user clicks finish / answers -> draft with real citations & revisit_question_turn_id
        r3 = ai.submit_turn(user_id=user["id"], seat_id=seat_id, request_id="req3", user_input="守住陪妈妈的时间", finish_now=True)
        assert r3["type"] == "draft"
        assert "看一次海" in r3["candidate_wish"]
        assert r3["revisit_question_turn_id"] is not None
        assert r3["can_switch_tone"] is True

        # Single tone switch allowed; 2nd attempt rejected!
        t1 = ai.switch_tone_once(user_id=user["id"], seat_id=seat_id, target_tone="gentle", request_id="tone1")
        assert "愿明年温柔而坚定地" in t1["candidate_wish"]
        with pytest.raises(HTTPException) as e_tone2:
            ai.switch_tone_once(user_id=user["id"], seat_id=seat_id, target_tone="firm", request_id="tone2")
        assert e_tone2.value.status_code == 409

        # Confirm & seal
        sealed = confirm_seal_wish(pg, cipher, clock, user_id=user["id"], seat_id=seat_id, confirmed_explicitly=True, expected_draft_version=observed_draft_version(pg, seat_id))

        # Late AI turn after seal is rejected!
        with pytest.raises(HTTPException) as e_late:
            ai.submit_turn(user_id=user["id"], seat_id=seat_id, request_id="req_late", user_input="补充一句")
        assert e_late.value.status_code == 409

        # Before the user's choice, only the original question and display metadata are readable.
        clock.set(datetime(2027, 12, 24, 0, 0, 0, tzinfo=BJ_TZ))
        step1 = open_my_wish(pg, cipher, clock, user_id=user["id"], sealed_wish_id=sealed["sealed_wish_id"])
        assert step1["stage"] == "REVISIT_QUESTION"
        assert set(step1) == {"stage", "sealed_wish_id", "sealed_at", "unlock_date", "revisit_question"}
        assert datetime.fromisoformat(step1["sealed_at"]).astimezone(BJ_TZ).date().isoformat() == "2026-12-24"
        assert step1["revisit_question"]

        # Answer revisit question -> reveals side-by-side comparison + analysis + wish!
        step2 = open_my_wish(
            pg, cipher, clock, user_id=user["id"], sealed_wish_id=sealed["sealed_wish_id"],
            revisit_action="ANSWER", revisit_new_answer="今年终于休了年假，陪妈妈去了海边",
        )
        assert step2["stage"] == "OPENED"
        assert step2["revisit_status"] == "ANSWERED"
        assert step2["revisit_new_answer"] == "今年终于休了年假，陪妈妈去了海边"
        assert step2["revisit_old_answer"]
        assert step2["ai_assisted_label"] is True

        # Repeat open reuses opening without re-asking!
        step3 = open_my_wish(pg, cipher, clock, user_id=user["id"], sealed_wish_id=sealed["sealed_wish_id"])
        assert step3["stage"] == "OPENED"


def test_ai_hard_4_followup_cap_and_timeout_fallback():
    start = datetime(2026, 12, 24, 21, 30, 0, tzinfo=BJ_TZ)
    with _setup(start) as (pg, pay_gw, cfg, cipher, clock):
        with pg.transaction("api") as conn:
            u1 = resolve_or_create_user(conn, cfg, openid="wx_ai_cap", now=clock.now_utc())
        _buy_paid(pg, pay_gw, cfg, clock, u1, intent="ci_cap")
        seat_id = list_my_wishes(pg, clock, user_id=u1["id"])["items"][0]["my_seat_id"]

        # Misbehaving model that ALWAYS tries to ask -> server caps at 4 followups and forces draft on 5th call!
        bad_provider = MockAIGuideProvider(fail_mode="always_ask")
        ai = AIGuideService(pg, cipher, cfg, clock, provider=bad_provider)
        for i in range(1, 5):
            r = ai.submit_turn(user_id=u1["id"], seat_id=seat_id, request_id=f"c{i}", user_input=f"回答{i}")
            assert r["type"] == "ask"
            assert r["followup_count"] == i
        # 5th submit (after 4 followups) MUST return draft, NEVER a 5th ask!
        r5 = ai.submit_turn(user_id=u1["id"], seat_id=seat_id, request_id="c5", user_input="最后回答")
        assert r5["type"] == "draft"

        # Timeout fault injection -> returns handwritten fallback, preserves input, logs usage failures without losing data!
        with pg.transaction("api") as conn:
            u2 = resolve_or_create_user(conn, cfg, openid="wx_ai_fail", now=clock.now_utc())
        _buy_paid(pg, pay_gw, cfg, clock, u2, intent="ci_fail")
        seat2 = list_my_wishes(pg, clock, user_id=u2["id"])["items"][0]["my_seat_id"]
        ai_timeout = AIGuideService(pg, cipher, cfg, clock, provider=MockAIGuideProvider(fail_mode="timeout"))
        fb = ai_timeout.submit_turn(user_id=u2["id"], seat_id=seat2, request_id="ft1", user_input="我想考过驾照")
        assert fb["type"] == "fallback_handwritten"
        assert fb["preserved_input"] == "我想考过驾照"
        assert fb["followup_count"] == 0  # Retryable failure did NOT burn user's follow-up turns!


def test_sms_reminders_cards_admin_reconciliation_and_worker():
    start = datetime(2026, 12, 24, 21, 30, 0, tzinfo=BJ_TZ)
    with _setup(start) as (pg, pay_gw, cfg, cipher, clock):
        # 1) Admin creates promo batch + exports ZIP + vendor activates via private activation_token
        batch = create_promo_batch(pg, cfg, clock, batch_name="XMAS26", prefix="XM", count=2)
        assert len(batch) == 2
        zip_bytes = export_promo_batch_zip(pg, cfg, batch_name="XMAS26")
        assert zip_bytes[:2] == b"PK"

        with pg.transaction("api") as conn:
            vendor = resolve_or_create_user(conn, cfg, openid="wx_v_ops", now=clock.now_utc())
            buyer = resolve_or_create_user(conn, cfg, openid="wx_b_ops", now=clock.now_utc())

        activate_vendor_code(
            pg, pay_gw, cipher, clock,
            identity_verified=True, activation_token=batch[0]["activation_token"],
            user_id=vendor["id"], openid=vendor["openid"],
            display_name="圣诞摊主", phone="13900139000", real_name="李四",
        )
        with pg.transaction("api") as conn:
            ent, _, _ = issue_promo_entitlement_for_scan(
                conn, buyer_user_id=buyer["id"], buyer_openid=buyer["openid"],
                promo_code=batch[0]["code"], now=clock.now_utc(),
            )
            assert ent

        paid = _buy_paid(pg, pay_gw, cfg, clock, buyer, entry_source="DIRECT_SCAN", promo_ent=ent, intent="ci_ops1")
        exp_id = paid["experience_id"]
        seat_id = list_my_wishes(pg, clock, user_id=buyer["id"])["items"][0]["my_seat_id"]

        # Seal wish & render body-free commemorative ticket PNG & share card QR
        save_wish_draft(pg, cipher, clock, user_id=buyer["id"], seat_id=seat_id, wish_text="秘密愿望文本ABC")
        sealed = confirm_seal_wish(
            pg, cipher, clock, user_id=buyer["id"], seat_id=seat_id,
            confirmed_explicitly=True,
            expected_draft_version=observed_draft_version(pg, seat_id),
        )
        ticket_png = render_commemorative_ticket_png(
            ticket_no=sealed["ticket_no"],
            unlock_date=sealed["unlock_date"],
            remaining_days=sealed["remaining_days_at_seal"],
            home_url=f"{cfg.public_base_url}/h5",
        )
        assert ticket_png[:8] == b"\x89PNG\r\n\x1a\n"
        assert "秘密愿望文本ABC".encode("utf-8") not in ticket_png

        card_png = render_share_card_qr_png(url=f"{cfg.public_base_url}/h5/b/{sealed['blessing_card_token']}", header="Blessing", subtitle="Free")
        assert card_png[:8] == b"\x89PNG\r\n\x1a\n"
        jssdk = build_jssdk_signature(cfg, page_url="https://hope.example.com/h5/app#top")
        assert jssdk["appId"] == cfg.wx_appid and len(jssdk["signature"]) == 40

        # 2) SMS opt-in verification -> subscribe -> UNKNOWN status resolved via query without duplicate send -> phone purged!
        sms_prov = MockSmsProvider(unknown_then_sent=True)
        sms_svc = SmsReminderService(pg, cipher, cfg, clock, provider=sms_prov)
        sms_svc.request_verification_code(user_id=buyer["id"], phone="13811112222")
        code = sms_prov.sent_codes["13811112222"]
        sub = sms_svc.subscribe_unlock_reminder(user_id=buyer["id"], experience_id=exp_id, phone="13811112222", code=code)
        assert sub["status"] == "ACTIVE"

        # Worker runs at +70s -> executes fixed 300 fen split!
        clock.advance(seconds=70)
        w1 = run_worker_cycle(pg, pay_gw, sms_svc, cfg, clock)
        assert any(j["type"] == "PROFIT_SHARE" and j["result"]["outcome"] == "SUCCESS" for j in w1["jobs"])

        # Vendor dashboard shows fixed ¥3 settled, ZERO wish body!
        vd = get_vendor_dashboard(pg, clock=clock, period="all", vendor_openid=vendor["openid"])
        assert vd["summary"]["settled_commission_fen"] == 300
        beyond = get_vendor_dashboard(pg, clock=clock, period="all", vendor_openid=vendor["openid"], offset=200)
        assert beyond["orders"] == [] and beyond["summary"] == vd["summary"]
        assert vd["orders"][0]["payout_status"] == "已到账"
        assert "秘密愿望" not in str(vd)

        # Disabling promo code doesn't disturb existing order
        disable_promo_code(pg, clock, code=batch[0]["code"], reason="活动结束", operator_id="admin1")

        # Jump to unlock date -> worker cycle 1 enters UNKNOWN_PENDING_QUERY, after backoff cycle 2 queries status and marks SENT WITHOUT re-sending!
        clock.set(datetime(2027, 12, 24, 0, 1, 0, tzinfo=BJ_TZ))
        w_sms1 = run_worker_cycle(pg, pay_gw, sms_svc, cfg, clock)
        assert w_sms1["sms"][0]["status"] == "UNKNOWN_PENDING_QUERY"
        assert len(sms_prov.sent_reminders) == 1

        clock.advance(seconds=35)
        w_sms2 = run_worker_cycle(pg, pay_gw, sms_svc, cfg, clock)
        assert w_sms2["sms"][0]["status"] == "SENT_CONFIRMED_BY_QUERY"
        assert len(sms_prov.sent_reminders) == 1  # NO duplicate SMS sent!

        # Verify phone number was purged after SENT
        with pg.transaction("api") as conn:
            srow = conn.execute("SELECT status, phone_encrypted, phone_purged_at FROM sms_subscriptions WHERE id = %s", (sub["subscription_id"],)).fetchone()
            assert srow["status"] == "SENT"
            assert srow["phone_encrypted"] == ""
            assert srow["phone_purged_at"] is not None

        # Reconciliation & privacy-preserving metrics
        assert get_daily_reconciliation(pg, operator_id="admin1", clock=clock)["orders"]["paid_orders"] == 0
        rec = get_daily_reconciliation(pg, operator_id="admin1", clock=clock, day=start.date())
        assert rec["orders"]["paid_orders"] == 1
        assert rec["splits"]["actual_split_fen"] == 300
        assert rec["diff_expected_minus_actual_split_fen"] == 0

        metrics = get_funnel_metrics(pg)
        assert metrics["funnel"]["promo_codes"]["generated"] == 2
        assert metrics["funnel"]["qualified_scan_paid_orders"] == 1
        assert metrics["funnel"]["paid_orders"] == 1
        assert metrics["funnel"]["buyer_sealed"] is None
        assert "秘密愿望" not in str(metrics)
