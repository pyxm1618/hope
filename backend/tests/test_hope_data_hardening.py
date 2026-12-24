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
from tests.pg_test_helper import isolated_test_schema, make_test_hope_settings, observed_draft_version
from tests.test_hope_m3_experiences import _buy_legacy_experience, _setup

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
        exp_id = _buy_legacy_experience(pg, gateway, cfg, clock, owner, seat_count=4)["experience_id"]
        bound_seat, pending_seat, gift_seat = (
            s["seat_id"] for s in lifecycle.list_sent_seats(pg, clock, buyer_user_id=buyer, experience_id=exp_id)["seats"]
        )
        def invite(seat):
            return lifecycle.create_self_write_invite(pg, cipher, clock, buyer_user_id=buyer, seat_id=seat,
                sender_display_name="写信人", attached_note_body="模拟便笺", buyer_private_memo="私人模拟备注")
        bound = invite(bound_seat)
        pending = invite(pending_seat)
        lifecycle.confirm_claim_invite(pg, cipher, clock, token=bound["token"],
            claimer_user_id=companion, claimer_display_name="同伴")
        lifecycle.save_wish_draft(pg, cipher, clock, user_id=companion, seat_id=bound_seat, wish_text="同伴模拟愿望")
        sealed = lifecycle.confirm_seal_wish(pg, cipher, clock, user_id=companion, seat_id=bound_seat,
            expected_draft_version=observed_draft_version(pg, bound_seat), confirmed_explicitly=True)
        def blessing():
            return lifecycle.submit_free_blessing(pg, cipher, clock, blessing_card_token=sealed["blessing_card_token"],
                author_user_id=buyer, author_display_name="祝福人", body="保留已送出的祝福", confirmed_recipient=True)
        assert blessing() == blessing()
        seat = lifecycle.list_my_wishes(pg, clock, user_id=buyer)["items"][0]["my_seat_id"]
        lifecycle.save_wish_draft(pg, cipher, clock, user_id=buyer, seat_id=seat, wish_text="模拟愿望")
        active = lifecycle.share_sentence_with_companion(pg, cipher, clock, author_user_id=buyer, seat_id=seat,
            target_user_id=companion, expected_draft_version=observed_draft_version(pg, seat))
        gift = lifecycle.seal_gifted_wish(pg, cipher, clock, buyer_user_id=buyer, seat_id=gift_seat,
            author_display_name="赠送人", recipient_label="收礼人", buyer_private_memo="试验备注", body="模拟赠言")
        def apply():
            return lifecycle.apply_for_gift_claim(pg, clock, card_token=gift["card_token"], applicant_user_id=guest)
        assert apply() == apply()
        lifecycle.delete_own_private_content(pg, clock, user_id=buyer, impact_acknowledged=True)
        assert lifecycle.list_live_shared_sentences_for_target(pg, cipher, clock, viewer_user_id=companion, experience_id=exp_id) == []
        with pytest.raises(HTTPException) as missing:
            apply()
        assert missing.value.status_code == 404
        claim = lifecycle.confirm_claim_invite(pg, cipher, clock, token=pending["token"],
            claimer_user_id=guest, claimer_display_name="后领取者")
        assert not claim["attached_note_bound"]
        with pg.transaction() as conn:
            assert conn.execute("SELECT sentence_encrypted FROM shared_sentences WHERE id=%s",
                (active["shared_sentence_id"],)).fetchone()["sentence_encrypted"] == ""
            assert conn.execute("SELECT status,verify_code FROM gift_claim_requests").fetchone() == {
                "status": "INVALIDATED", "verify_code": ""}
        clock.set(UNLOCKED)
        received = lifecycle.open_experience_items(pg, cipher, clock, user_id=companion, experience_id=exp_id)
        note = received["received_notes"][0]
        assert note["body"] == "模拟便笺"
        assert [b["body"] for b in received["free_blessings"]] == ["保留已送出的祝福"]
        assert not lifecycle.open_experience_items(pg, cipher, clock, user_id=guest, experience_id=exp_id)["received_notes"]
        def report(reporter):
            return lifecycle.submit_content_report(pg, clock, reporter_user_id=reporter, target_type="SEALED_NOTE",
                target_id=note["note_id"], reason="模拟举报")
        assert report(companion) == report(companion)
        with pytest.raises(HTTPException) as hidden:
            report(guest)
        assert hidden.value.status_code == 404
