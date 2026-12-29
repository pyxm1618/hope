"""Offline migration and data-lifecycle contracts using isolated synthetic schemas."""
from collections import Counter
from datetime import datetime
from shutil import copy2

import pytest
from fastapi import HTTPException

from app.hope import experiences as lifecycle
from app.hope.auth import resolve_or_create_user
from app.hope.clock import BJ_TZ
from app.hope.pg import MIGRATIONS_DIR, PgDatabase
from app.hope.reporting import ReportQuery, read_report
from tests.pg_test_helper import (
    isolated_test_schema, make_test_hope_settings, invite_test_friend, seal_test_friend, complete_test_erasure,
)
from tests.test_hope_m4_ai_sms_ops import _buy_paid, _setup

START = datetime(2026, 12, 24, 21, 30, tzinfo=BJ_TZ)
UNLOCKED = datetime(2027, 12, 24, 12, tzinfo=BJ_TZ)
MIGRATION = "0026_hope_data_hardening.sql"


def duplicates(conn):
    rows = conn.execute("""SELECT contype, count(*) AS n FROM pg_constraint
        WHERE connamespace=current_schema()::regnamespace
        GROUP BY contype, conrelid, pg_get_constraintdef(oid) HAVING count(*)>1""").fetchall()
    counts = Counter()
    for row in rows:
        counts[row["contype"]] += row["n"] - 1
    return counts


def test_upgrade_preserves_version_history_and_eliminates_only_equivalent_constraints(tmp_path):
    for migration in MIGRATIONS_DIR.glob("*.sql"):
        if migration.name < MIGRATION:
            copy2(migration, tmp_path)
    with isolated_test_schema() as dsn:
        pg = PgDatabase(make_test_hope_settings(dsn), migrations_dir=tmp_path)
        try:
            with pg.transaction() as conn:
                assert duplicates(conn) == {"c": 14, "f": 10, "u": 4}
                conn.execute("CREATE TABLE upgrade_example (a int PRIMARY KEY, b int CHECK (b>0), c int CHECK (c>=0))")
                conn.execute("INSERT INTO upgrade_example VALUES (1,1,0)")
                versions = conn.execute("SELECT * FROM schema_migrations ORDER BY version").fetchall()
            copy2(MIGRATIONS_DIR / MIGRATION, tmp_path)
            assert pg.migrate(migrations_dir=tmp_path) == [MIGRATION]
            assert pg.migrate(migrations_dir=tmp_path) == []
            with pg.transaction() as conn:
                assert not duplicates(conn)
                assert conn.execute("SELECT * FROM upgrade_example").fetchone() == {"a": 1, "b": 1, "c": 0}
                assert conn.execute("SELECT * FROM schema_migrations WHERE version<%s ORDER BY version", (MIGRATION,)).fetchall() == versions
                keys = {row["indexname"] for row in conn.execute("SELECT indexname FROM pg_indexes WHERE schemaname=current_schema()")}
                assert {"idx_orders_vendor_paid", "idx_orders_promo_code", "idx_entitlements_code_created",
                        "idx_promo_codes_vendor", "idx_support_cases_appeal", "idx_audit_events_resource"} <= keys
        finally:
            pg.close()


def test_snapshot_quotas_preserve_other_principals_and_parse_saved_cursor():
    with _setup(START) as (pg, _, _, _, clock):
        query = ReportQuery()
        a, b = {"sub": "operator A"}, {"sub": "operator B"}
        first = read_report(pg, clock, query, "orders", actor=a)["snapshot"]
        other = read_report(pg, clock, query, "orders", actor=b)["snapshot"]
        # Advance the synthetic clock to make the intended oldest selection explicit.
        for second in range(1, 17):
            clock.set(START.replace(second=second))
            read_report(pg, clock, query, "orders", actor=a)
        with pytest.raises(HTTPException, match="快照") as exc:
            read_report(pg, clock, query, "orders", actor=a, snapshot=first)
        assert exc.value.status_code == 404
        with pytest.raises(HTTPException, match="快照") as exc:
            read_report(pg, clock, query, "orders", actor=a, snapshot=other)
        assert exc.value.status_code == 404
        assert read_report(pg, clock, query, "orders", actor=b, snapshot=other)["snapshot"] == other
        with pg.transaction() as conn:
            pools = conn.execute("SELECT slot,requester,principal_slot FROM operational_report_snapshots").fetchall()
        assert len(pools) == 17
        assert all(1 <= r["slot"] <= 32 and 1 <= r["principal_slot"] <= 16 for r in pools)


def test_private_content_withdrawal_preserves_recipient_copy_and_deduplicates_submissions():
    with _setup(START) as (pg, gateway, cfg, cipher, clock):
        with pg.transaction() as conn:
            buyer, companion, guest = (
                resolve_or_create_user(conn, cfg, openid=f"data-hardening-{tag}", now=clock.now_utc())["id"]
                for tag in ("buyer", "companion", "guest")
            )
            owner = conn.execute("SELECT * FROM users WHERE id=%s", (buyer,)).fetchone()
        exp_id = _buy_paid(pg, gateway, cfg, clock, owner, seat_count=3)["experience_id"]
        bound = invite_test_friend(pg, cfg, clock, buyer, exp_id, body="测试来信")
        pending = invite_test_friend(pg, cfg, clock, buyer, exp_id, index=1)
        lifecycle.confirm_claim_invite(pg, cipher, clock, token=bound["token"], claimer_user_id=companion)
        seal_test_friend(pg, cfg, clock, companion, bound)
        seat = lifecycle.list_my_wishes(pg, clock, user_id=buyer)["items"][0]["my_seat_id"]
        lifecycle.save_wish_draft(pg, cipher, clock, user_id=buyer, seat_id=seat, wish_text="待删除的草稿")
        assert complete_test_erasure(pg, clock, buyer, exp_id)["own_drafts"] == 1
        with pytest.raises(HTTPException) as invalid:
            lifecycle.confirm_claim_invite(pg, cipher, clock, token=pending["token"], claimer_user_id=guest)
        assert invalid.value.status_code == 409
        with pg.transaction() as conn:
            assert conn.execute("SELECT status,body_encrypted FROM sealed_notes WHERE attached_invite_id=%s",
                                (pending["invite_id"],)).fetchone() == {"status": "UNDELIVERED_VOID", "body_encrypted": ""}
            assert conn.execute("SELECT current_wish_encrypted FROM wish_drafts WHERE seat_id=%s",
                                (seat,)).fetchone()["current_wish_encrypted"] == ""
        clock.set(UNLOCKED)
        received = lifecycle.open_experience_items(pg, cipher, clock, user_id=companion, experience_id=exp_id)
        note = received["received_notes"][0]
        assert "body" not in note
        assert lifecycle.read_letter(pg, cipher, clock, experience_id=exp_id, user_id=companion,
                                     note_id=note["note_id"])["body"] == "测试来信"
        def report(reporter):
            return lifecycle.submit_content_report(pg, clock, reporter_user_id=reporter, target_type="SEALED_NOTE",
                target_id=note["note_id"], reason="模拟举报")
        assert report(companion) == report(companion)
        with pytest.raises(HTTPException) as hidden:
            report(guest)
        assert hidden.value.status_code == 404
