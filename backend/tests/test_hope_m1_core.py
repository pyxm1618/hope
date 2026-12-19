from __future__ import annotations

import base64
import os
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
import pytest

from app.hope.clock import (
    BJ_TZ,
    Clock,
    add_calendar_months,
    checkout_unlock_date_window,
    end_of_bj_day_utc,
    is_quote_valid,
    is_unlock_date_valid_for_paid_at,
    is_unlocked,
    is_within_write_window,
    unlock_date_bounds_for_bj_day,
)
from app.hope.config import price_fen_for_seats, validate_hope_settings
from app.hope.crypto import CryptoError, FieldCipher
from app.hope.jobs import claim_due_jobs, complete_job, enqueue_job, reschedule_job
from app.hope.pg import PgDatabase
from tests.pg_test_helper import isolated_test_schema, make_test_hope_settings


def test_calendar_rules_midnight_dst_and_naive_rejection():
    # Technical design §7 required calendar cases:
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

    # Exclusive quote cutoff at Beijing midnight
    cutoff = end_of_bj_day_utc(date(2026, 12, 24))
    assert is_quote_valid(cutoff, datetime(2026, 12, 24, 23, 59, 59, tzinfo=BJ_TZ)) is True
    assert is_quote_valid(cutoff, datetime(2026, 12, 25, 0, 0, 0, tzinfo=BJ_TZ)) is False

    # Midnight-crossing checkout: 2026-12-24 23:59:30 BJ with 15 min window
    t_cross = datetime(2026, 12, 24, 23, 59, 30, tzinfo=BJ_TZ).astimezone(timezone.utc)
    c_min, c_max, c_def, spans = checkout_unlock_date_window(t_cross, pay_window_minutes=15)
    assert spans is True
    assert c_min == date(2027, 6, 25)
    assert c_max == date(2029, 12, 24)
    assert c_def == date(2027, 12, 24)

    # Actual paid at 2026-12-25 00:00:05 BJ
    t_paid = datetime(2026, 12, 25, 0, 0, 5, tzinfo=BJ_TZ).astimezone(timezone.utc)
    assert is_unlock_date_valid_for_paid_at(date(2027, 12, 24), t_paid) is True
    assert is_unlock_date_valid_for_paid_at(date(2027, 6, 24), t_paid) is False

    # Write window strictly 24 real hours even across DST-bearing aware timezone (e.g. America/New_York spring forward)
    ny = ZoneInfo("America/New_York")
    dst_paid = datetime(2026, 3, 7, 12, 0, 0, tzinfo=ny)
    assert is_within_write_window(dst_paid, dst_paid.astimezone(timezone.utc) + timedelta(hours=23, minutes=59)) is True
    assert is_within_write_window(dst_paid, dst_paid.astimezone(timezone.utc) + timedelta(hours=24)) is False

    # Naive datetimes MUST be rejected across all time helpers
    naive = datetime(2027, 12, 24, 0, 0, 0)
    with pytest.raises(ValueError):
        is_unlocked(date(2027, 12, 24), naive)
    with pytest.raises(ValueError):
        is_within_write_window(naive, t_paid)
    with pytest.raises(ValueError):
        checkout_unlock_date_window(naive)

    # Unlock strictly at 00:00 Beijing time
    assert is_unlocked(date(2027, 12, 24), datetime(2027, 12, 23, 23, 59, 59, tzinfo=BJ_TZ)) is False
    assert is_unlocked(date(2027, 12, 24), datetime(2027, 12, 24, 0, 0, 0, tzinfo=BJ_TZ)) is True


def test_pricing_and_strict_production_config_validation():
    assert [price_fen_for_seats(n) for n in range(2, 7)] == [1000, 1500, 2000, 2500, 3000]
    with pytest.raises(ValueError):
        price_fen_for_seats(1)
    with pytest.raises(ValueError):
        price_fen_for_seats(7)
    with pytest.raises(ValueError):
        price_fen_for_seats(True)  # type: ignore[arg-type]

    # Production environment rejects mock_mode=True
    with pytest.raises(ValueError, match="严禁开启 MOCK_MODE"):
        validate_hope_settings(make_test_hope_settings("postgresql://localhost/hope_test", app_env="production"))

    # Fixed commission != 300 rejected
    with pytest.raises(ValueError):
        validate_hope_settings(make_test_hope_settings("postgresql://localhost/hope_test", fixed_commission_fen=200))

    # Merchant max ratio < 30% rejected
    with pytest.raises(ValueError):
        validate_hope_settings(make_test_hope_settings("postgresql://localhost/hope_test", merchant_max_split_bps=2500))

    # Unknown / empty SMS provider rejected (no bypass!)
    for bad_sms in ("", "none", "unknown"):
        with pytest.raises(ValueError, match="SMS_PROVIDER"):
            validate_hope_settings(make_test_hope_settings("postgresql://localhost/hope_test", sms_provider=bad_sms))

    # SQLite URL rejected
    with pytest.raises(ValueError, match="PostgreSQL"):
        validate_hope_settings(make_test_hope_settings("sqlite:///tmp/test.db"))


def test_cipher_mandatory_aad_rotation_and_hmac_versioning():
    k1 = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    k2 = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")

    # Duplicate key_id rejected
    with pytest.raises(CryptoError, match="Duplicate"):
        FieldCipher.from_config_string(f"k1={k1},k1={k2}")

    c1 = FieldCipher.from_config_string(f"k1={k1}")
    # Empty AAD rejected
    with pytest.raises(CryptoError, match="AAD"):
        c1.encrypt_text("secret", aad="")

    ct = c1.encrypt_text("明年带妈妈去看海", aad="seat:1")
    assert ct.startswith("v1:k1:")
    assert "看海" not in ct
    assert c1.decrypt_text(ct, aad="seat:1") == "明年带妈妈去看海"
    with pytest.raises(CryptoError):
        c1.decrypt_text(ct, aad="seat:2")

    # Malformed base64 wrapped as CryptoError (never raw binascii.Error)
    with pytest.raises(CryptoError):
        c1.decrypt_text("v1:k1:!!!not-base64!!!", aad="seat:1")

    # Phone & code hashes survive primary key rotation!
    ph1 = c1.hash_phone("13800138000")
    ch1 = c1.hash_code("654321", salt=f"smsv:1:{ph1}")
    with pytest.raises(CryptoError):
        c1.hash_phone("+86 13800138000")  # Strict 11-digit mainland CN phone

    c2 = FieldCipher.from_config_string(f"k2={k2},k1={k1}")
    assert c2.decrypt_text(ct, aad="seat:1") == "明年带妈妈去看海"
    assert ph1 in c2.phone_hash_candidates("13800138000")
    assert c2.verify_code_hash("654321", f"smsv:1:{ph1}", ch1) is True
    assert c2.verify_code_hash("000000", f"smsv:1:{ph1}", ch1) is False


def test_pg_migrations_realm_guard_job_budget_and_db_invariants():
    with isolated_test_schema() as test_dsn:
        clock = Clock(datetime(2026, 12, 24, 21, 30, 0, tzinfo=BJ_TZ))
        cfg = make_test_hope_settings(test_dsn)

        # Missing migrations directory must fail loudly
        with pytest.raises(FileNotFoundError):
            PgDatabase(cfg, clock=clock, migrations_dir=Path("/nonexistent/migrations/dir"))

        pg = PgDatabase(cfg, clock=clock)
        try:
            assert pg.migrate() == []

            # Different realm is blocked EVEN WHEN run_migrations=False!
            other_cfg = make_test_hope_settings(
                test_dsn,
                base_overrides={"wx_appid": "wxabcdef1234567890"},
            )
            with pytest.raises(ValueError, match="身份/商户或环境不符"):
                PgDatabase(other_cfg, clock=clock, run_migrations=False)

            # Same realm with run_migrations=False succeeds cleanly
            pg_readonly_mig = PgDatabase(cfg, clock=clock, run_migrations=False)
            pg_readonly_mig.close()

            # ---- Job Queue: SKIP LOCKED, backoff preservation, & budget exhaustion ----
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
                        max_attempts=2,
                    )
                # Backoff preservation: reschedule future job, then duplicate enqueue with earlier run_after MUST NOT pull it forward!
                enqueue_job(
                    conn,
                    job_type="PROFIT_SHARE",
                    dedupe_key="split:backoff",
                    payload={"order_id": 99},
                    run_after=now + timedelta(seconds=120),
                    now=now,
                    max_attempts=3,
                )
                enqueue_job(
                    conn,
                    job_type="PROFIT_SHARE",
                    dedupe_key="split:backoff",
                    payload={"order_id": 99},
                    run_after=now,  # Earlier timestamp must be ignored!
                    now=now,
                    max_attempts=3,
                )
                # Conflicting job_type on same dedupe_key rejected
                with pytest.raises(ValueError, match="job_type"):
                    enqueue_job(
                        conn,
                        job_type="OTHER_JOB",
                        dedupe_key="split:backoff",
                        payload={},
                        run_after=now,
                        now=now,
                    )

            # Concurrent workers get disjoint job sets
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
            assert len(combined) == 3 and len(set(combined)) == 3
            assert "split:backoff" not in combined

            # Simulate worker crash: expire lease -> reclaim attempt 2 -> expire lease again -> MUST retire to FAILED (never attempt 3!)
            clock.advance(seconds=65)
            reclaimed = claim_due_jobs(pg, job_types=["PROFIT_SHARE"], worker_id="w_r2", clock=clock, limit=10)
            assert len(reclaimed) == 3 and all(j.attempts == 2 for j in reclaimed)

            clock.advance(seconds=65)
            after_budget = claim_due_jobs(pg, job_types=["PROFIT_SHARE"], worker_id="w_r3", clock=clock, limit=10)
            # Only split:backoff is now due (130s > 120s); the 3 exhausted jobs MUST NOT be reclaimed!
            assert [j.dedupe_key for j in after_budget] == ["split:backoff"]
            with pg.transaction("api") as conn:
                failed_cnt = conn.execute(
                    "SELECT COUNT(*) AS c FROM background_jobs WHERE dedupe_key LIKE 'split:order:%' AND status = 'FAILED'"
                ).fetchone()["c"]
                audit_cnt = conn.execute(
                    "SELECT COUNT(*) AS c FROM audit_events WHERE event_type = 'JOB_BUDGET_EXHAUSTED'"
                ).fetchone()["c"]
                assert failed_cnt == 3 and audit_cnt == 3

            # ---- DB Invariant Negative Tests ----
            with pg.transaction("api") as conn:
                u = conn.execute(
                    "INSERT INTO users (env_mode, appid, openid, created_at, updated_at) VALUES ('mock', %s, 'u_inv', %s, %s) RETURNING id",
                    (cfg.wx_appid, now, now),
                ).fetchone()["id"]
                u2 = conn.execute(
                    "INSERT INTO users (env_mode, appid, openid, created_at, updated_at) VALUES ('mock', %s, 'u_inv2', %s, %s) RETURNING id",
                    (cfg.wx_appid, now, now),
                ).fetchone()["id"]

            # 1) Wrong pricing formula (6 seats at 1000 fen) rejected by DB CHECK
            with pytest.raises(psycopg.errors.CheckViolation):
                with pg.transaction("api") as conn:
                    conn.execute(
                        """
                        INSERT INTO orders (
                            out_trade_no, buyer_user_id, buyer_openid, checkout_intent, entry_source,
                            after_sales_terms_version, after_sales_agreed_at, seat_count, amount_fen,
                            payment_appid, payment_mchid, unlock_date, quote_valid_until, order_expires_at,
                            created_at, updated_at
                        )
                        VALUES ('BAD_PRICE', %s, 'u_inv', 'ci_bad_p', 'ORGANIC', 'v1', %s, 6, 1000, %s, %s, '2027-12-24', %s, %s, %s, %s)
                        """,
                        (u, now, cfg.wx_appid, cfg.wxpay_mchid, now, now, now, now),
                    )

            # 2) ORGANIC order with 300 fen commission rejected by DB CHECK
            with pytest.raises(psycopg.errors.CheckViolation):
                with pg.transaction("api") as conn:
                    conn.execute(
                        """
                        INSERT INTO orders (
                            out_trade_no, buyer_user_id, buyer_openid, checkout_intent, entry_source,
                            after_sales_terms_version, after_sales_agreed_at, seat_count, amount_fen,
                            commission_fen, commission_rule_version, profit_sharing_enabled,
                            payment_appid, payment_mchid, unlock_date, quote_valid_until, order_expires_at,
                            created_at, updated_at
                        )
                        VALUES ('BAD_COMM', %s, 'u_inv', 'ci_bad_c', 'ORGANIC', 'v1', %s, 2, 1000, 300, 'FIXED_300_V1', TRUE, %s, %s, '2027-12-24', %s, %s, %s, %s)
                        """,
                        (u, now, cfg.wx_appid, cfg.wxpay_mchid, now, now, now, now),
                    )

            # 3) Seat capacity trigger blocks 3rd seat on a 2-seat experience & duplicate BUYER seat
            with pg.transaction("api") as conn:
                oid = conn.execute(
                    """
                    INSERT INTO orders (
                        out_trade_no, transaction_id, buyer_user_id, buyer_openid, checkout_intent, entry_source,
                        after_sales_terms_version, after_sales_agreed_at, seat_count, amount_fen,
                        payment_appid, payment_mchid, unlock_date, quote_valid_until, order_expires_at,
                        pay_status, paid_at, write_deadline_at, created_at, updated_at
                    )
                    VALUES ('OK_ORD', 'TX_OK', %s, 'u_inv', 'ci_ok', 'ORGANIC', 'v1', %s, 2, 1000, %s, %s, '2027-12-24', %s, %s, 'PAID', %s, %s, %s, %s)
                    RETURNING id
                    """,
                    (u, now, cfg.wx_appid, cfg.wxpay_mchid, now, now, now, now + timedelta(hours=24), now, now),
                ).fetchone()["id"]
                eid = conn.execute(
                    """
                    INSERT INTO experiences (experience_no, order_id, buyer_user_id, seat_count, unlock_date, paid_at, write_deadline_at, created_at, updated_at)
                    VALUES ('EXP_OK', %s, %s, 2, '2027-12-24', %s, %s, %s, %s)
                    RETURNING id
                    """,
                    (oid, u, now, now + timedelta(hours=24), now, now),
                ).fetchone()["id"]
                conn.execute(
                    """
                    INSERT INTO seats (experience_id, seat_index, role, mode, status, holder_user_id, claimed_at, created_at, updated_at)
                    VALUES (%s, 1, 'BUYER', 'SELF_WRITE', 'CLAIMED', %s, %s, %s, %s)
                    """,
                    (eid, u, now, now, now),
                )

            with pytest.raises(psycopg.errors.RaiseException, match="exceeds experience seat_count"):
                with pg.transaction("api") as conn:
                    conn.execute(
                        "INSERT INTO seats (experience_id, seat_index, role, created_at, updated_at) VALUES (%s, 3, 'COMPANION', %s, %s)",
                        (eid, now, now),
                    )

            # 4) Mismatched unlock_date on sms_subscriptions rejected by composite FK
            with pytest.raises(psycopg.errors.ForeignKeyViolation):
                with pg.transaction("api") as conn:
                    conn.execute(
                        """
                        INSERT INTO sms_subscriptions (
                            experience_id, user_id, unlock_date, phone_hash, phone_encrypted,
                            consented_at, created_at, updated_at
                        )
                        VALUES (%s, %s, '2028-01-01', 'h', 'e', %s, %s, %s)
                        """,
                        (eid, u2, now, now, now),
                    )
        finally:
            pg.close()
