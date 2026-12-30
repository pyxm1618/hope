from __future__ import annotations

import os
from datetime import datetime
from typing import Any

from contextlib import contextmanager

import pytest
from tests.pg_test_helper import create_historical_order, guide_test_wish, invite_test_friend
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
from app.hope.clock import BJ_TZ, Clock, anniversary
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


def _buy_paid(pg, pay_gw, cfg, clock, user: dict[str, Any], *, entry_source="ORGANIC", promo_ent="",
              intent="ci_m4", seat_count=2, historical=False) -> dict[str, Any]:
    """Opt in only to seed a pre-0055 account's additional personal purchases."""
    purchase = create_historical_order if historical else create_order
    o = purchase(
        pg, pay_gw, cfg, clock,
        buyer_user_id=user["id"], buyer_openid=user["openid"],
        seat_count=seat_count, unlock_date_str=anniversary(clock.now_utc()).isoformat(), checkout_intent=intent,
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


def test_ai_guided_direct_open_tone_switch_and_idempotency():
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

        # Turn 3: user clicks finish / answers -> draft with original citations, without an anniversary prompt
        r3 = ai.submit_turn(user_id=user["id"], seat_id=seat_id, request_id="req3", user_input="守住陪妈妈的时间", finish_now=True)
        assert r3["type"] == "draft"
        assert r3["candidate_wish"] == "守住陪妈妈的时间"
        assert r3["cited_turn_ids"] and "revisit_question_turn_id" not in r3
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

        with pg.transaction() as conn:
            columns = conn.execute("SELECT revisit_question_encrypted, revisit_old_answer_encrypted FROM sealed_wishes WHERE id=%s", (sealed["sealed_wish_id"],)).fetchone()
            assert list(columns.values()) == ["", ""]
            # Simulate a legacy record. The opening path must not load even a
            # broken legacy question, nor touch those archived fields.
            conn.execute("UPDATE sealed_wishes SET revisit_question_encrypted='legacy-unreadable' WHERE id=%s", (sealed["sealed_wish_id"],))
        clock.set(datetime(2027, 12, 24, 0, 0, 0, tzinfo=BJ_TZ))
        for first in (True, False):
            result = open_my_wish(pg, cipher, clock, user_id=user["id"], sealed_wish_id=sealed["sealed_wish_id"])
            assert result["stage"] == "OPENED" and result["first_open"] is first
            assert result["ai_assisted_label"] is True
            assert result["final_wish"] == r3["candidate_wish"]
            assert not any(k.startswith("revisit") for k in result) and "outcome" not in result
            assert datetime.fromisoformat(result["sealed_at"]).astimezone(BJ_TZ).date().isoformat() == "2026-12-24"
        with pg.transaction() as conn:
            assert conn.execute("SELECT revisit_question_encrypted FROM sealed_wishes WHERE id=%s", (sealed["sealed_wish_id"],)).fetchone()["revisit_question_encrypted"] == "legacy-unreadable"


def test_ai_can_ask_beyond_four_and_timeout_preserves_input():
    start = datetime(2026, 12, 24, 21, 30, 0, tzinfo=BJ_TZ)
    with _setup(start) as (pg, pay_gw, cfg, cipher, clock):
        with pg.transaction("api") as conn:
            u1 = resolve_or_create_user(conn, cfg, openid="wx_ai_cap", now=clock.now_utc())
        _buy_paid(pg, pay_gw, cfg, clock, u1, intent="ci_cap")
        seat_id = list_my_wishes(pg, clock, user_id=u1["id"])["items"][0]["my_seat_id"]

        # A useful fifth question must not be replaced by the opening words.
        bad_provider = MockAIGuideProvider(fail_mode="always_ask")
        ai = AIGuideService(pg, cipher, cfg, clock, provider=bad_provider)
        for i in range(1, 5):
            r = ai.submit_turn(user_id=u1["id"], seat_id=seat_id, request_id=f"c{i}", user_input=f"回答{i}")
            assert r["type"] == "ask"
            assert r["followup_count"] == i
        # A request to write may not turn a noncompliant question into a made-up draft.
        r5 = ai.submit_turn(user_id=u1["id"], seat_id=seat_id, request_id="c5", user_input="最后回答")
        assert r5["type"] == "ask" and r5["followup_count"] == 5
        assert "max_followups" not in r5
        r6 = ai.submit_turn(user_id=u1["id"], seat_id=seat_id, request_id="c6", user_input="试写", finish_now=True)
        assert r6["type"] == "fallback_handwritten" and "candidate_wish" not in r6
        assert r6["error_code"] == "MODEL_UNHELPFUL_ASK"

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

        # Seal the guided wish and check that the ticket omits its contents.
        guide_test_wish(pg, cfg, clock, buyer["id"], seat_id)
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

        invitation = invite_test_friend(pg, cfg, clock, buyer["id"], exp_id)
        card_png = render_share_card_qr_png(url=f"{cfg.public_base_url}/h5/c/{invitation['token']}", header="Invite", subtitle="Friend")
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

        metrics = get_funnel_metrics(pg, clock=clock)
        assert metrics["funnel"]["promo_codes"]["generated"] == 2
        assert metrics["funnel"]["qualified_scan_paid_orders"] == 1
        assert metrics["funnel"]["paid_orders"] == 1
        assert metrics["funnel"]["buyer_sealed"] is None
        assert "秘密愿望" not in str(metrics)


def test_ai_provider_attempt_budget_is_shared_and_paid_attempts_include_timeouts():
    from dataclasses import replace

    start = datetime(2026, 12, 24, 21, 30, tzinfo=BJ_TZ)
    with _setup(start) as (pg, pay_gw, cfg, cipher, clock):
        with pg.transaction("api") as conn:
            u1 = resolve_or_create_user(conn, cfg, openid="wx_budget_one", now=clock.now_utc())
            u2 = resolve_or_create_user(conn, cfg, openid="wx_budget_two", now=clock.now_utc())
        _buy_paid(pg, pay_gw, cfg, clock, u1, intent="ci_budget_one")
        _buy_paid(pg, pay_gw, cfg, clock, u2, intent="ci_budget_two")
        # Simulate a budget reduction after both purchases.
        cfg = replace(cfg, ai_day_attempt_budget=2)
        seat1 = list_my_wishes(pg, clock, user_id=u1["id"])["items"][0]["my_seat_id"]
        seat2 = list_my_wishes(pg, clock, user_id=u2["id"])["items"][0]["my_seat_id"]

        timeout = MockAIGuideProvider(fail_mode="timeout")
        service1 = AIGuideService(pg, cipher, cfg, clock, provider=timeout)
        fallback = service1.submit_turn(user_id=u1["id"], seat_id=seat1, request_id="first", user_input="我想坚持运动")
        assert fallback["error_code"] == "MODEL_TIMEOUT"
        assert timeout.call_count == 2  # Both timed-out attempts were reserved, not just successful responses.

        normal = MockAIGuideProvider()
        service2 = AIGuideService(pg, cipher, cfg, clock, provider=normal)
        blocked = service2.submit_turn(user_id=u2["id"], seat_id=seat2, request_id="second", user_input="我想学会一首歌")
        assert blocked["type"] == "fallback_handwritten" and blocked["error_code"] == "AI_DAILY_BUDGET"
        assert blocked["current_wish"] == "我想学会一首歌" and normal.call_count == 0
        with pg.transaction("api") as conn:
            assert conn.execute("SELECT attempts FROM ai_daily_budgets").fetchone()["attempts"] == 2
            assert conn.execute("SELECT guide_attempts FROM ai_seat_budgets WHERE seat_id = %s", (seat1,)).fetchone()["guide_attempts"] == 2


def test_ai_inflight_guide_excludes_concurrent_tone_without_using_its_budget():
    import threading
    from concurrent.futures import ThreadPoolExecutor

    start = datetime(2026, 12, 24, 21, 30, tzinfo=BJ_TZ)
    with _setup(start) as (pg, pay_gw, cfg, cipher, clock):
        with pg.transaction("api") as conn:
            user = resolve_or_create_user(conn, cfg, openid="wx_serial_guide", now=clock.now_utc())
        _buy_paid(pg, pay_gw, cfg, clock, user, intent="ci_serial_guide")
        seat = list_my_wishes(pg, clock, user_id=user["id"])["items"][0]["my_seat_id"]
        started, complete = threading.Event(), threading.Event()

        class PausedProvider(MockAIGuideProvider):
            def next_step(self, **kwargs):
                started.set()
                assert complete.wait(10)
                return super().next_step(**kwargs)

        guide = AIGuideService(pg, cipher, cfg, clock, provider=PausedProvider())
        tone = AIGuideService(pg, cipher, cfg, clock, provider=MockAIGuideProvider())
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(guide.submit_turn, user_id=user["id"], seat_id=seat, request_id="guide", user_input="我想学画画")
            try:
                assert started.wait(10)
                with pytest.raises(HTTPException) as busy:
                    tone.switch_tone_once(user_id=user["id"], seat_id=seat, target_tone="firm", request_id="tone")
                assert busy.value.status_code == 503
            finally:
                complete.set()
            assert pending.result(timeout=10)["type"] == "ask"

        with pg.transaction("api") as conn:
            assert conn.execute("SELECT tone_attempts FROM ai_seat_budgets").fetchone()["tone_attempts"] == 0


@pytest.mark.parametrize("payload", [
    None,
    {"type": "ask", "question": None, "options": ["短", "长"]},
    {"type": "ask", "question": "下一步？", "options": "短或长"},
    {"type": "ask", "question": "下一步？", "options": ["短", None]},
    {"type": "draft", "candidate_wish": None, "cited_turn_ids": []},
    {"type": "draft", "candidate_wish": "完成画作", "cited_turn_ids": 1},
    {"type": "draft", "candidate_wish": "完成画作", "cited_turn_ids": [True]},
    {"type": "draft", "candidate_wish": "完成画作", "cited_turn_ids": [], "revisit_question_turn_id": 4},
    {"type": "draft", "candidate_wish": "完成画作", "cited_turn_ids": [], "slots": {"wanted": []}},
])
def test_ai_malformed_provider_fields_are_rejected(payload):
    from app.hope.ai_guide import validate_guide_payload

    with pytest.raises(ValueError):
        validate_guide_payload(payload, {1})


def test_ai_malformed_payload_preserves_draft_without_turn_or_fabricated_wish():
    from app.hope.ai_guide import AIProviderResult

    start = datetime(2026, 12, 24, 21, 30, tzinfo=BJ_TZ)
    with _setup(start) as (pg, pay_gw, cfg, cipher, clock):
        with pg.transaction("api") as conn:
            user = resolve_or_create_user(conn, cfg, openid="wx_malformed_provider", now=clock.now_utc())
        _buy_paid(pg, pay_gw, cfg, clock, user, intent="ci_malformed_provider")
        seat = list_my_wishes(pg, clock, user_id=user["id"])["items"][0]["my_seat_id"]

        class IncompleteProvider(MockAIGuideProvider):
            def next_step(self, **kwargs):
                return AIProviderResult(
                    {"type": "draft", "candidate_wish": None, "cited_turn_ids": []},
                    "mock", "mock", 100, 25, 3,
                )

        service = AIGuideService(pg, cipher, cfg, clock, provider=IncompleteProvider())
        result = service.submit_turn(user_id=user["id"], seat_id=seat, request_id="malformed", user_input="我想和家人多见面")
        assert result["type"] == "fallback_handwritten" and result["error_code"] == "MODEL_BAD_OUTPUT"
        assert result["current_wish"] == "我想和家人多见面"
        with pg.transaction("api") as conn:
            assert conn.execute("SELECT role FROM ai_turns").fetchall() == [{"role": "USER_INITIAL"}]
            ledger = conn.execute("SELECT * FROM ai_usage_ledger").fetchone()
            assert not ledger["success"] and ledger["completion_tokens"] == 25
            assert conn.execute("SELECT NOT ai_finished AS editing FROM wish_drafts").fetchone()["editing"]


def test_deepseek_wire_limits_output_without_real_provider_contact(monkeypatch):
    import httpx
    from dataclasses import replace
    from app.hope.ai_guide import DeepSeekAIGuideProvider, MAX_COMPLETION_TOKENS, MAX_HISTORY_TURN_CHARS
    from app.hope.config import DEEPSEEK_BASE

    cfg = make_test_hope_settings("postgresql://example.invalid/hope_test")
    cfg = replace(cfg, base=replace(cfg.base, mock_mode=False), deepseek_api_key="fixture-key", deepseek_base_url=DEEPSEEK_BASE, deepseek_model="deepseek-flash")
    requests = []

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def post(self, url, *, headers, json):
            requests.append(json)
            return httpx.Response(200, json={
                "model": "deepseek-flash",
                "usage": {"prompt_tokens": 35, "completion_tokens": 12},
                "choices": [{"finish_reason": "stop", "message": {"content":
                    '{"opening_state":"explore","type":"ask","question":"想起什么？","options":[],'
                    '"candidate_wish":null,"analysis":null,'
                    '"slots":null}'}}],
            })

    monkeypatch.setattr(httpx, "Client", FakeClient)
    DeepSeekAIGuideProvider(cfg).next_step(
        turns=[{"id": 1, "role": "USER_INITIAL", "content": "愿" * 1000 + "只在原稿"}],
        slots={}, followup_count=0, force_draft=False,
    )
    [request] = requests
    import json
    assert request["model"] == "deepseek-flash"
    assert request["max_tokens"] == MAX_COMPLETION_TOKENS == 8192
    assert request["reasoning_effort"] == "max" and request["thinking"] == {"type":"enabled"}
    assert request["response_format"] == {"type":"json_object"}
    assert json.loads(request["messages"][1]["content"])["current"]["text"] == "【最初的想法】" + "愿" * MAX_HISTORY_TURN_CHARS
    assert "temperature" not in request


def test_sms_recovers_unsubmitted_claim_and_honors_revoked_consent_before_io():
    start = datetime(2026, 12, 24, 21, 30, tzinfo=BJ_TZ)
    with _setup(start) as (pg, pay_gw, cfg, cipher, clock):
        p = MockSmsProvider()
        service = SmsReminderService(pg, cipher, cfg, clock, provider=p)
        work = []
        for idx, phone in enumerate(("13800000001", "13800000002")):
            with pg.transaction("api") as conn:
                user = resolve_or_create_user(conn, cfg, openid=f"wx_claim_{idx}", now=clock.now_utc())
            paid = _buy_paid(pg, pay_gw, cfg, clock, user, intent=f"ci_claim_{idx}")
            seat = list_my_wishes(pg, clock, user_id=user["id"])["items"][0]["my_seat_id"]
            guide_test_wish(pg, cfg, clock, user["id"], seat)
            save_wish_draft(pg, cipher, clock, user_id=user["id"], seat_id=seat, wish_text="我想写日记")
            confirm_seal_wish(pg, cipher, clock, user_id=user["id"], seat_id=seat, confirmed_explicitly=True,
                              expected_draft_version=observed_draft_version(pg, seat))
            service.request_verification_code(user_id=user["id"], phone=phone)
            sub = service.subscribe_unlock_reminder(user_id=user["id"], experience_id=paid["experience_id"], phone=phone, code=p.sent_codes[phone])
            work.append((user, paid, sub))

        clock.set(datetime(2027, 12, 24, 0, 5, tzinfo=BJ_TZ))
        first = service._claim_due_reminder("worker-outgoing", [])
        assert first["id"] == work[0][2]["subscription_id"] and not first["query_only"]
        with pg.transaction("worker") as conn:
            assert conn.execute("SELECT status FROM sms_subscriptions WHERE id = %s", (work[1][2]["subscription_id"],)).fetchone()["status"] == "ACTIVE"
        clock.advance(seconds=18)
        assert not service._begin_reminder_io(first, "worker-outgoing", sending=True)
        new_owner_result = service.dispatch_due_reminders(worker_id="worker-incoming", limit=1)
        assert new_owner_result == [{"subscription_id": first["id"], "status": "SENT"}]

        second = service._claim_due_reminder("worker-incoming", [])
        user, paid, _ = work[1]
        assert service.cancel_unlock_reminder(user_id=user["id"], experience_id=paid["experience_id"])["cancelled"]
        assert not service._begin_reminder_io(second, "worker-incoming", sending=True)
        assert len(p.sent_reminders) == 1


@pytest.mark.parametrize("extra", [
    {}, {"revisit": None}, {"revisit": "R1"}, {"revisit": 71}, {"revisit": True}, {"revisit": ["R1"]},
    {"cited_turn_ids": [71]}, {"cited_turn_ids": [72]}, {"cited_turn_ids": [71, 72]},
    {"revisit_question_turn_id": 71}, {"cited_turn_ids": [True]},
])
def test_deepseek_first_idea_does_not_create_a_revisit(monkeypatch, extra):
    from app.hope.ai_guide import AIProviderError, AIProviderResult, DeepSeekAIGuideProvider, validate_guide_payload
    provider = DeepSeekAIGuideProvider(make_test_hope_settings("postgresql://example.invalid/hope_test"))
    def reply(messages, *, schema):
        assert "revisit" not in messages[0]["content"] and "revisit" not in schema["properties"]
        assert "turn_id" not in str(messages)
        return AIProviderResult({"type":"draft","candidate_wish":"明年春天去海边看一次日出", **extra},
                                "mock","mock",601,252,1)
    monkeypatch.setattr(provider,"_call_chat",reply)
    def run():
        return provider.next_step(turns=[{"id":71,"role":"USER_INITIAL","content":"明年春天去海边看一次日出，就这么写。"}],
                                  slots={},followup_count=0,force_draft=True)
    if not extra:
        checked = validate_guide_payload(run().payload,set())
        assert checked["cited_turn_ids"] == [] and "revisit_question_turn_id" not in checked
    else:
        with pytest.raises(AIProviderError) as failure:
            run()
        assert failure.value.code == "MODEL_BAD_OUTPUT"
        assert (failure.value.prompt_tokens, failure.value.completion_tokens) == (601, 252)


@pytest.mark.parametrize("blank", ["", "  ", "\t\n", "　" * 160])
def test_optional_model_text_allows_bounded_blank_values(blank):
    from app.hope.ai_guide import sanitize_slots, validate_guide_payload

    slots = {"wanted": blank, "must_preserve": None, "success_signal": "看到日出"}
    ask = validate_guide_payload({"type": "ask", "question": "想去哪里？", "slots": slots}, set())
    assert sanitize_slots(ask["slots"]) == {**slots, "wanted": None}
    draft = validate_guide_payload({"type": "draft", "candidate_wish": "去看海", "analysis": blank,
                                    "cited_turn_ids": []}, set())
    assert draft["analysis"] == ""


@pytest.mark.parametrize("invalid", [
    {"slots": {"wanted": " " * 161}}, {"slots": False}, {"analysis": " " * 401},
    {"analysis": 0}, {"candidate_wish": "  "}, {"cited_turn_ids": [7]}, {"revisit_question_turn_id": 7},
])
def test_optional_model_blanks_preserve_required_validation(invalid):
    from app.hope.ai_guide import validate_guide_payload

    with pytest.raises(ValueError):
        validate_guide_payload({"type": "draft", "candidate_wish": "去看海", "analysis": " ",
                                "slots": {"wanted": ""}, "cited_turn_ids": [], **invalid}, set())


@pytest.mark.parametrize("operation", ["guide", "tone"])
def test_failed_usage_tracks_injected_deepseek_in_isolated_mode(monkeypatch, operation):
    from app.hope.ai_guide import AIProviderError, DeepSeekAIGuideProvider

    with _setup(datetime(2026,12,24,20,tzinfo=BJ_TZ)) as (pg,gw,cfg,cipher,clock):
        assert cfg.mock_mode
        with pg.transaction() as conn:
            buyer=resolve_or_create_user(conn,cfg,openid="provider-failure-fixture",now=clock.now_utc())
        _buy_paid(pg,gw,cfg,clock,buyer)
        seat=list_my_wishes(pg,clock,user_id=buyer["id"])["items"][0]["my_seat_id"]
        if operation=="tone":
            guide_test_wish(pg,cfg,clock,buyer["id"],seat)
        provider = DeepSeekAIGuideProvider(cfg)
        def fail(messages, *, schema=None):
            assert (schema is not None) == (operation == 'guide')
            raise AIProviderError("MODEL_BAD_OUTPUT", "fixture", retryable=False,
                                  prompt_tokens=601, completion_tokens=252)
        monkeypatch.setattr(provider, "_call_chat", fail)
        service=AIGuideService(pg,cipher,cfg,clock,provider=provider)
        who=dict(seat_id=seat,user_id=buyer["id"],request_id="fixture")
        if operation=="guide":
            result=service.submit_turn(**who,user_input="想看海")
            assert result["error_code"]=="MODEL_BAD_OUTPUT"
        else:
            with pytest.raises(HTTPException) as failure:
                service.switch_tone_once(**who,target_tone="firm")
            assert failure.value.status_code==502
        with pg.transaction() as conn:
            ledger=conn.execute("SELECT * FROM ai_usage_ledger WHERE seat_id=%s AND request_id='fixture'",(seat,)).fetchall()
        [row]=ledger
        assert row["provider"]=="deepseek" and row["success"] is False
        assert (row["prompt_tokens"],row["completion_tokens"])==(601,252)
