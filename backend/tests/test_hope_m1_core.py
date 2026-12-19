from __future__ import annotations

import base64
import os
import threading
from datetime import date, datetime, timedelta, timezone

import psycopg
import pytest

from app.config import Settings
from app.hope.clock import (
    BJ_TZ,
    Clock,
    add_calendar_months,
    checkout_unlock_date_window,
    is_unlock_date_valid_for_paid_at,
    is_unlocked,
    is_within_write_window,
    unlock_date_bounds_for_bj_day,
)
from app.hope.config import (
    HopeSettings,
    load_hope_settings,
    price_fen_for_seats,
    validate_hope_settings,
)
from app.hope.crypto import CryptoError, FieldCipher
from app.hope.jobs import claim_due_jobs, complete_job, enqueue_job, reschedule_job
from app.hope.pg import PgDatabase


TEST_DB_URL = os.getenv("TEST_DATABASE_URL", "postgresql://localhost/hope_test")


def _reset_schema(db_url: str) -> None:
    with psycopg.connect(db_url, autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public;")


def _make_settings(db_url: str = TEST_DB_URL, **overrides) -> HopeSettings:
    base = Settings(
        mock_mode=True,
        port=8000,
        public_base_url="http://127.0.0.1:8000",
        db_path=os.devnull,  # type: ignore[arg-type]
        app_secret="test-secret-key-for-hope-123456",
        admin_password="admin-test-password-123",
        commission_bps=3000,
        allow_self_purchase_split=False,
        split_delay_seconds=65,
        order_expire_minutes=15,
        support_wechat="hope_cs",
        support_phone="13800138000",
        wx_appid="wx1234567890abcdef",
        wx_appsecret="mock_secret",
        wx_subscribe_template_id="",
        wx_subscribe_fields="",
        enable_wx_shipping_upload=False,
        wxpay_mchid="1600001234",
        wxpay_apiv3_key="1" * 32,
        wxpay_cert_serial_no="SERIAL123456",
        wxpay_private_key_path=os.devnull,  # type: ignore[arg-type]
        wxpay_public_key_id="",
        wxpay_public_key_path=os.devnull,  # type: ignore[arg-type]
        wxpay_cert_dir=os.devnull,  # type: ignore[arg-type]
        wx_channel="h5",
    )
    cfg = load_hope_settings(base)
    data = {f.name: getattr(cfg, f.name) for f in cfg.__dataclass_fields__.values()}
    data["database_url"] = db_url
    data.update(overrides)
    return HopeSettings(**data)


def test_calendar_rules_and_midnight_intersection():
    # Technical design §7 required calendar cases:
    # 2027-12-24 -> default 2028-12-24
    min1, max1, def1 = unlock_date_bounds_for_bj_day(date(2027, 12, 24))
    assert def1 == date(2028, 12, 24)
    assert min1 == date(2028, 6, 24)
    assert max1 == date(2030, 12, 24)

    # 2028-02-29 -> default 2029-02-28 (leap clamping)
    min2, max2, def2 = unlock_date_bounds_for_bj_day(date(2028, 2, 29))
    assert def2 == date(2029, 2, 28)
    assert min2 == date(2028, 8, 29)
    assert max2 == date(2031, 2, 28)

    # 2026-08-31 -> min 2027-02-28, max 2029-08-31
    min3, max3, def3 = unlock_date_bounds_for_bj_day(date(2026, 8, 31))
    assert min3 == date(2027, 2, 28)
    assert max3 == date(2029, 8, 31)
    assert def3 == date(2027, 8, 31)
    assert add_calendar_months(date(2026, 8, 31), 6) == date(2027, 2, 28)

    # Midnight-crossing checkout: 2026-12-24 23:59:30 BJ with 15 min window -> spans to 2026-12-25
    t_cross = datetime(2026, 12, 24, 23, 59, 30, tzinfo=BJ_TZ).astimezone(timezone.utc)
    c_min, c_max, c_def, spans = checkout_unlock_date_window(t_cross, pay_window_minutes=15)
    assert spans is True
    assert c_min == date(2027, 6, 25)  # 2027-06-24 is rejected!
    assert c_max == date(2029, 12, 24)
    assert c_def == date(2027, 12, 24)

    # Actual paid at 2026-12-25 00:00:05 BJ -> 2027-12-24 still valid, 2027-06-24 invalid
    t_paid = datetime(2026, 12, 25, 0, 0, 5, tzinfo=BJ_TZ).astimezone(timezone.utc)
    assert is_unlock_date_valid_for_paid_at(date(2027, 12, 24), t_paid) is True
    assert is_unlock_date_valid_for_paid_at(date(2027, 6, 24), t_paid) is False

    # Write window: [paid_at, paid_at + 24h)
    assert is_within_write_window(t_paid, t_paid) is True
    assert is_within_write_window(t_paid, t_paid + timedelta(hours=23, minutes=59, seconds=59)) is True
    assert is_within_write_window(t_paid, t_paid + timedelta(hours=24)) is False

    # Unlock strictly at 00:00 Beijing time
    before_unlock = datetime(2027, 12, 23, 23, 59, 59, tzinfo=BJ_TZ).astimezone(timezone.utc)
    at_unlock = datetime(2027, 12, 24, 0, 0, 0, tzinfo=BJ_TZ).astimezone(timezone.utc)
    assert is_unlocked(date(2027, 12, 24), before_unlock) is False
    assert is_unlocked(date(2027, 12, 24), at_unlock) is True


def test_pricing_and_config_validation():
    assert [price_fen_for_seats(n) for n in range(2, 7)] == [1000, 1500, 2000, 2500, 3000]
    with pytest.raises(ValueError):
        price_fen_for_seats(1)
    with pytest.raises(ValueError):
        price_fen_for_seats(7)

    bad_comm = _make_settings(fixed_commission_fen=200)
    with pytest.raises(ValueError):
        validate_hope_settings(bad_comm)

    bad_ratio = _make_settings(merchant_max_split_bps=2500)
    with pytest.raises(ValueError):
        validate_hope_settings(bad_ratio)


def test_cipher_roundtrip_aad_and_key_rotation():
    k1 = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    k2 = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")

    c1 = FieldCipher.from_config_string(f"k1={k1}")
    ct = c1.encrypt_text("明年带妈妈去看海", aad="seat:1")
    assert ct.startswith("v1:k1:")
    assert "看海" not in ct
    assert c1.decrypt_text(ct, aad="seat:1") == "明年带妈妈去看海"

    with pytest.raises(CryptoError):
        c1.decrypt_text(ct, aad="seat:2")

    # Rotate primary to k2 while keeping k1 for decryption
    c2 = FieldCipher.from_config_string(f"k2={k2},k1={k1}")
    assert c2.decrypt_text(ct, aad="seat:1") == "明年带妈妈去看海"
    ct2 = c2.encrypt_text("新愿望", aad="seat:1")
    assert ct2.startswith("v1:k2:")
    assert c2.decrypt_text(ct2, aad="seat:1") == "新愿望"


def test_pg_migrations_realm_guard_and_skip_locked_jobs():
    _reset_schema(TEST_DB_URL)
    clock = Clock(datetime(2026, 12, 24, 21, 30, 0, tzinfo=BJ_TZ))
    cfg = _make_settings()
    pg = PgDatabase(cfg, clock=clock)
    try:
        # Re-running migrate is strictly idempotent
        assert pg.migrate() == []

        # Different realm is blocked
        other_cfg = _make_settings(
            base=Settings(**{**cfg.base.__dict__, "wx_appid": "wxabcdef1234567890"})
        )
        with pytest.raises(ValueError, match="身份/商户或环境不符"):
            PgDatabase(other_cfg, clock=clock)

        # Enqueue 3 due jobs and 1 future job
        now = clock.now_utc()
        with pg.transaction("api") as conn:
            for i in range(3):
                enqueue_job(
                    conn,
                    job_type="PROFIT_SHARE",
                    dedupe_key=f"split:order:{i}",
                    payload={"order_id": i},
                    run_after=now,
                    now=now,
                )
            # Duplicate dedupe_key must not create a second row
            enqueue_job(
                conn,
                job_type="PROFIT_SHARE",
                dedupe_key="split:order:0",
                payload={"order_id": 0},
                run_after=now,
                now=now,
            )
            enqueue_job(
                conn,
                job_type="PROFIT_SHARE",
                dedupe_key="split:order:future",
                payload={"order_id": 99},
                run_after=now + timedelta(seconds=65),
                now=now,
            )

        # Concurrent workers claiming with FOR UPDATE SKIP LOCKED get disjoint sets
        results: list[list[str]] = [[], []]
        barrier = threading.Barrier(2)

        def worker(idx: int) -> None:
            barrier.wait()
            jobs = claim_due_jobs(pg, job_types=["PROFIT_SHARE"], worker_id=f"w{idx}", clock=clock, limit=2)
            results[idx] = [j.dedupe_key for j in jobs]

        t1 = threading.Thread(target=worker, args=(0,))
        t2 = threading.Thread(target=worker, args=(1,))
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        combined = results[0] + results[1]
        assert len(combined) == 3
        assert len(set(combined)) == 3
        assert "split:order:future" not in combined

        # Stale lease cannot overwrite after lease expiry and reclaim
        clock.advance(seconds=65)
        reclaimed = claim_due_jobs(pg, job_types=["PROFIT_SHARE"], worker_id="w_reclaim", clock=clock, limit=10)
        reclaimed_keys = {j.dedupe_key for j in reclaimed}
        assert "split:order:future" in reclaimed_keys
        assert "split:order:0" in reclaimed_keys

        # Complete reclaimed job and verify stale lease_version fails
        j0 = next(j for j in reclaimed if j.dedupe_key == "split:order:0")
        stale = type(j0)(
            id=j0.id,
            job_type=j0.job_type,
            dedupe_key=j0.dedupe_key,
            payload=j0.payload,
            attempts=j0.attempts,
            max_attempts=j0.max_attempts,
            lease_version=j0.lease_version - 1,
            lease_owner="old_worker",
        )
        assert reschedule_job(pg, stale, run_after=clock.now_utc(), last_error="stale", clock=clock) is False
        assert complete_job(pg, j0, clock=clock) is True
    finally:
        pg.close()
