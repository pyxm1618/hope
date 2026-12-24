"""Functional acceptance with temporary PostgreSQL, synthetic participants and in-memory providers."""
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace

import pytest
from tests.pg_test_helper import seal_test_buyer
from fastapi import HTTPException

from app.hope.auth import resolve_or_create_user
from app.hope.clock import BJ_TZ, Clock
from app.hope.experiences import open_experience_items
from app.hope.sms import MockSmsProvider, SmsReminderService
from app.hope import worker
from test_hope_m4_ai_sms_ops import _buy_paid, _setup


def test_verification_is_bound_to_a_participating_future_experience():
    with _setup(datetime(2026, 12, 24, 20, tzinfo=BJ_TZ)) as (pg, pay, cfg, cipher, clock):
        with pg.transaction("api") as conn:
            people = [resolve_or_create_user(conn, cfg, openid="scope_" + k, now=clock.now_utc())
                      for k in ("buyer", "visitor")]
        buyer, visitor = people
        a, b = [_buy_paid(pg, pay, cfg, clock, buyer, intent="scope_" + k)["experience_id"] for k in ("one", "two")]
        for eid in (a, b):
            seal_test_buyer(pg, cfg, clock, buyer["id"], eid)
        provider = MockSmsProvider()
        service = SmsReminderService(pg, cipher, cfg, clock, provider)
        for exp in (a, b):
            with pytest.raises(HTTPException) as denied:
                service.request_verification_code(user_id=visitor["id"], experience_id=exp, phone="13800000001")
            assert denied.value.status_code == 404
            with pytest.raises(HTTPException) as opened:
                open_experience_items(pg, cipher, clock, user_id=visitor["id"], experience_id=exp)
            assert opened.value.status_code == 404 and opened.value.detail == "没有可访问的体验"
        assert not provider.sent_codes
        service.request_verification_code(user_id=buyer["id"], experience_id=a, phone="13800000001")
        code = provider.sent_codes["13800000001"]
        with pytest.raises(HTTPException) as rejected:
            service.subscribe_unlock_reminder(user_id=buyer["id"], experience_id=b, phone="13800000001", code=code)
        assert rejected.value.status_code == 400
        sub = service.subscribe_unlock_reminder(user_id=buyer["id"], experience_id=a, phone="13800000001", code=code)
        assert sub["status"] == "ACTIVE"
        clock.set(datetime(2027, 12, 24, tzinfo=BJ_TZ))
        with pytest.raises(HTTPException) as ended:
            service.request_verification_code(user_id=buyer["id"], experience_id=a, phone="13800000002")
        assert ended.value.status_code == 400 and "13800000002" not in provider.sent_codes


@pytest.mark.parametrize("boundary", ["account", "phone", "service"])
def test_daily_budget_is_reserved_before_provider_io(boundary):
    with _setup(datetime(2026, 12, 24, 23, 54, tzinfo=BJ_TZ)) as (pg, pay, cfg, cipher, clock):
        with pg.transaction("api") as conn:
            users = [resolve_or_create_user(conn, cfg, openid="budget_" + k, now=clock.now_utc())
                     for k in ("one", "two")]
        orders = [_buy_paid(pg, pay, cfg, clock, u, intent="order_" + str(i))["experience_id"] for i, u in enumerate(users)]
        for who, eid in zip(users, orders):
            seal_test_buyer(pg, cfg, clock, who["id"], eid)
        limits = {"account":"sms_verify_user_day_limit", "phone":"sms_verify_phone_day_limit", "service":"sms_verify_day_budget"}
        cfg = replace(cfg, **{limits[boundary]:1})
        provider = MockSmsProvider()
        service = SmsReminderService(pg, cipher, cfg, clock, provider)
        first, second = "13800000001", "13800000002"
        service.request_verification_code(user_id=users[0]["id"], experience_id=orders[0], phone=first)
        clock.advance(minutes=2)
        i = 0 if boundary == "account" else 1
        phone = first if boundary == "phone" else second
        with pytest.raises(HTTPException) as quota:
            service.request_verification_code(user_id=users[i]["id"], experience_id=orders[i], phone=phone)
        assert quota.value.status_code == 429 and "今日" in quota.value.detail
        clock.advance(minutes=6)  # next Beijing date
        service.request_verification_code(user_id=users[i]["id"], experience_id=orders[i], phone=phone)
        blocked = SmsReminderService(pg, cipher, replace(cfg, sms_verify_day_budget=0), clock, provider)
        with pytest.raises(HTTPException) as off:
            blocked.request_verification_code(user_id=users[i]["id"], experience_id=orders[i], phone=phone)
        assert off.value.status_code == 503
        # An injected mock phone provider keeps the test offline; enforce the live contract on a missing scope.
        live_shaped = SmsReminderService(pg, cipher, replace(cfg, app_env="staging", sms_provider="tencent",
                                                base=replace(cfg.base, mock_mode=False)), clock, provider)
        with pytest.raises(HTTPException) as needs_scope:
            live_shaped.request_verification_code(user_id=users[i]["id"], phone=phone)
        assert needs_scope.value.status_code == 400


@pytest.mark.parametrize("exhausted", [False, True])
def test_worker_provider_failure_reschedules_and_continues(monkeypatch, exhausted):
    def job(i, kind, payload):
        return SimpleNamespace(id=i, job_type=kind, payload=payload, lease_version=1, dedupe_key="sample", attempts=1)
    pending = iter([[job(1, "PROFIT_SHARE", {})], [job(2, "EXPERIENCE_DEADLINE_CLEANUP", {"experience_id": 1})], []])
    scheduled, escalated, closed = [], [], []
    def provider_unavailable(*args, **kwargs):
        raise RuntimeError("synthetic provider text must not propagate")
    def reschedule(pg, job, **kwargs):
        scheduled.append(kwargs["last_error"])
        return True, exhausted
    monkeypatch.setattr(worker, "claim_due_jobs", lambda *args, **kwargs: next(pending))
    monkeypatch.setattr(worker, "execute_profit_share_job", provider_unavailable)
    monkeypatch.setattr(worker, "reschedule_job", reschedule)
    monkeypatch.setattr(worker, "escalate_exhausted_job", lambda *args, **kwargs: escalated.append(kwargs["reason"]))
    monkeypatch.setattr(worker, "cleanup_expired_experience", lambda *args, **kwargs: {"purged":0})
    monkeypatch.setattr(worker, "complete_job", lambda pg, job, **kwargs: closed.append(job.id))
    r = worker.run_worker_cycle(None, None, SimpleNamespace(dispatch_due_reminders=lambda **k: []), None, Clock())
    assert r["jobs"][0]["error"] == "WORKER_JOB_ERROR" and closed == [2]
    assert scheduled == ["WORKER_JOB_ERROR"] and escalated == (["WORKER_JOB_ERROR"] if exhausted else [])

def test_prebound_gift_recipient_can_subscribe_and_open_on_the_agreed_date():
    from app.hope.experiences import (apply_for_gift_claim, confirm_gift_claim, list_sent_seats, seal_gifted_wish)
    with _setup(datetime(2026, 12, 24, 21, tzinfo=BJ_TZ)) as (pg, pay, cfg, cipher, clock):
        with pg.transaction("api") as conn:
            buyer, recipient = [resolve_or_create_user(conn, cfg, openid="gift_" + role, now=clock.now_utc())
                                for role in ("buyer", "recipient")]
        exp = _buy_paid(pg, pay, cfg, clock, buyer, intent="early-gift-test", legacy=True)["experience_id"]
        seat = list_sent_seats(pg, clock, buyer_user_id=buyer["id"], experience_id=exp)["seats"][0]["seat_id"]
        gift = seal_gifted_wish(pg, cipher, clock, buyer_user_id=buyer["id"], seat_id=seat,
                                author_display_name="测试赠送人", recipient_label="测试接收人",
                                buyer_private_memo="", body="下次一起去看看花")
        pending = apply_for_gift_claim(pg, clock, card_token=gift["card_token"],
                                       applicant_user_id=recipient["id"], applicant_display_name="同伴")
        bound = confirm_gift_claim(pg, clock, buyer_user_id=buyer["id"],
                                   claim_request_id=pending["claim_request_id"], verify_code=pending["verify_code"])
        assert not bound["can_open_immediately"]
        with pytest.raises(HTTPException) as early:
            open_experience_items(pg, cipher, clock, user_id=recipient["id"], experience_id=exp)
        assert early.value.status_code == 403 and "2027-12-24" in early.value.detail
        provider = MockSmsProvider()
        sms = SmsReminderService(pg, cipher, cfg, clock, provider)
        sms.request_verification_code(user_id=recipient["id"], experience_id=exp, phone="13800000001")
        sms.subscribe_unlock_reminder(user_id=recipient["id"], experience_id=exp, phone="13800000001",
                                      code=provider.sent_codes["13800000001"])
        clock.set(datetime(2027, 12, 24, tzinfo=BJ_TZ))
        opened = open_experience_items(pg, cipher, clock, user_id=recipient["id"], experience_id=exp)
        assert [(g["role"], g["body"]) for g in opened["gifts"]] == [("RECIPIENT", "下次一起去看看花")]


def test_last_daily_slot_is_reserved_once_across_two_eligible_accounts():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    with _setup(datetime(2026, 12, 24, 21, tzinfo=BJ_TZ)) as (pg, pay, cfg, cipher, clock):
        with pg.transaction("api") as conn:
            users = [resolve_or_create_user(conn, cfg, openid="parallel_" + str(i), now=clock.now_utc())
                     for i in (1, 2)]
        exp = [_buy_paid(pg, pay, cfg, clock, u, intent="parallel_" + str(i))["experience_id"] for i, u in enumerate(users)]
        for who, eid in zip(users, exp):
            seal_test_buyer(pg, cfg, clock, who["id"], eid)
        provider = MockSmsProvider()
        service = SmsReminderService(pg, cipher, replace(cfg, sms_verify_day_budget=1), clock, provider)
        waiting = Barrier(2)
        def submit(i):
            waiting.wait(timeout=4)
            try:
                service.request_verification_code(user_id=users[i]["id"], experience_id=exp[i], phone="1380000000"+str(i))
            except HTTPException as e:
                return e.status_code
            return 200
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(submit, (0, 1))) == [200, 429]
        assert len(provider.sent_codes) == 1

def test_synthetic_context_always_uses_mock_sms():
    from app.hope.config import validate_hope_settings
    from app.hope.sms import TencentCloudSmsProvider
    from tests.pg_test_helper import make_test_hope_settings
    cfg = make_test_hope_settings("postgresql://127.0.0.1/hope_test")
    service = SmsReminderService(None, cfg.build_cipher(), cfg, Clock())
    assert isinstance(service.provider, MockSmsProvider)
    for bad in (replace(cfg, sms_provider="tencent"), replace(cfg, sms_provider="tencent",
                base=replace(cfg.base, mock_mode=False), app_env="development")):
        with pytest.raises(ValueError, match="SMS_PROVIDER"):
            validate_hope_settings(bad)
        with pytest.raises(ValueError, match="SMS_PROVIDER"):
            SmsReminderService(None, cfg.build_cipher(), bad, Clock())
    with pytest.raises(ValueError, match="真实短信客户端"):
        TencentCloudSmsProvider(cfg)
    # A configured live provider cannot be passed into a synthetic service.
    live = replace(cfg, sms_provider="tencent", base=replace(cfg.base, mock_mode=False), app_env="staging")
    with pytest.raises(ValueError, match="真实短信客户端"):
        SmsReminderService(None, cfg.build_cipher(), cfg, Clock(), TencentCloudSmsProvider(live))


def test_migration_clears_only_obsolete_verification_ciphertext(tmp_path):
    from app.hope.pg import MIGRATIONS_DIR, PgDatabase
    from tests.pg_test_helper import isolated_test_schema, make_test_hope_settings

    old_tree = tmp_path / "old_sql"
    old_tree.mkdir()
    for p in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if p.name.startswith("0023_"):
            break
        (old_tree / p.name).symlink_to(p)
    with isolated_test_schema() as dsn:
        clock = Clock(datetime(2026, 12, 24, 21, tzinfo=BJ_TZ))
        cfg = make_test_hope_settings(dsn)
        pg = PgDatabase(cfg, clock=clock, migrations_dir=old_tree)
        try:
            with pg.transaction("api") as conn:
                now = clock.now_utc()
                buyer = resolve_or_create_user(conn, cfg, openid="migration_fixture", now=now)
                # Seed a historical paid order and its experience directly.
                # Current checkout code intentionally requires later migrations.
                exp_id = conn.execute("""
                    WITH historical_order AS (
                        INSERT INTO orders (
                            out_trade_no, transaction_id, buyer_user_id, buyer_openid, checkout_intent,
                            entry_source, after_sales_terms_version, after_sales_agreed_at,
                            seat_count, amount_fen, payer_total_fen, payment_appid, payment_mchid,
                            unlock_date, quote_valid_until, order_expires_at, pay_status,
                            paid_at, first_confirmed_at, write_deadline_at, created_at, updated_at
                        ) VALUES (
                            'migration_order','migration_transaction',%(buyer_id)s,%(openid)s,'migration_fixture',
                            'ORGANIC','migration_terms',%(now)s,2,1000,1000,%(appid)s,%(mchid)s,
                            '2027-12-24',%(now)s + interval '15 minutes',%(now)s + interval '15 minutes','PAID',
                            %(now)s,%(now)s,%(now)s + interval '24 hours',%(now)s,%(now)s
                        ) RETURNING id,buyer_user_id,seat_count,unlock_date,paid_at,write_deadline_at
                    )
                    INSERT INTO experiences (
                        experience_no,order_id,buyer_user_id,seat_count,unlock_date,
                        paid_at,write_deadline_at,created_at,updated_at
                    ) SELECT 'migration_experience',id,buyer_user_id,seat_count,unlock_date,
                             paid_at,write_deadline_at,%(now)s,%(now)s
                      FROM historical_order RETURNING id
                    """, {"buyer_id": buyer["id"], "openid": buyer["openid"], "now": now,
                          "appid": cfg.wx_appid, "mchid": cfg.wxpay_mchid}).fetchone()["id"]
                conn.execute("""INSERT INTO sms_verifications
                             (user_id, phone_hash, phone_encrypted, code_hash, expires_at, created_at, experience_id)
                             VALUES (%s,'fictional_hash','obsolete_fixture','fictional_code',%s,%s,%s)""",
                             (buyer["id"], clock.now_utc(), clock.now_utc(), exp_id))
                conn.execute("""INSERT INTO sms_subscriptions
                             (experience_id, user_id, purpose, unlock_date, phone_hash, phone_encrypted, status,
                              consented_at, created_at, updated_at)
                             VALUES (%s,%s,'UNLOCK_REMINDER','2027-12-24','different_fixture','subscription_fixture',
                                     'ACTIVE',%s,%s,%s)""",
                             (exp_id, buyer["id"], clock.now_utc(), clock.now_utc(), clock.now_utc()))
            # Prove what this migration itself does, not what happens
            # to be the newest migration when the suite runs.
            phone_migration = "0023_minimize_verification_phone.sql"
            (old_tree / phone_migration).symlink_to(MIGRATIONS_DIR / phone_migration)
            assert pg.migrate(migrations_dir=old_tree) == [phone_migration]
            with pg.transaction("api") as conn:
                row = conn.execute("SELECT experience_id, phone_hash, code_hash, phone_encrypted FROM sms_verifications").fetchone()
                assert dict(row) == {"experience_id":exp_id,"phone_hash":"fictional_hash",
                                     "code_hash":"fictional_code","phone_encrypted":None}
                assert conn.execute("SELECT phone_encrypted FROM sms_subscriptions").fetchone()["phone_encrypted"] == "subscription_fixture"
        finally:
            pg.close()
