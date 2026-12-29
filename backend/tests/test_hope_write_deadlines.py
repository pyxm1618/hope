"""Payment and per-recipient clocks on isolated PostgreSQL with synthetic participants."""
from contextlib import closing
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.hope import experiences as ex
from app.hope.ai_capacity import capacity_report
from app.hope.ai_guide import AIGuideService, MockAIGuideProvider
from app.hope.auth import resolve_or_create_user
from app.hope.bill_jobs import run_operational_alert_scan
from app.hope.orders import confirm_payment_from_wx_payload
from app.hope.worker import run_worker_cycle
from tests.pg_test_helper import guide_test_wish, invite_test_friend, seal_test_friend
from tests.test_hope_final_checkout import fixture
from tests.test_hope_final_review_recovery import _admin
from tests.test_hope_m4_ai_sms_ops import _buy_paid
from tests.test_hope_review_regressions import _wx_paid
from tests.test_hope_wechat_reminder import setup


def friends(pg, cfg, clock, count):
    with pg.transaction() as conn:
        return [resolve_or_create_user(conn, cfg, openid=f"recipient-{i}", now=clock.now_utc())["id"]
                for i in range(count)]


def assert_timing(record, now, deadline, days=7):
    assert datetime.fromisoformat(record["write_deadline_at"]) == deadline
    assert datetime.fromisoformat(record["server_now"]) == now
    assert record["claim_write_days"] == days


def test_last_second_claim_keeps_personal_deadline_after_order_cleanup(fixture):
    pg, gateway, cfg, clock, owner, _ = fixture
    cipher = cfg.build_cipher()
    buyer = owner["id"]
    early, late, outsider = friends(pg, cfg, clock, 3)
    paid_at = clock.now_utc()
    buyer_end = paid_at + timedelta(days=30)
    eid = _buy_paid(pg, gateway, cfg, clock, owner, seat_count=4)["experience_id"]
    first, last, unused = [invite_test_friend(pg, cfg, clock, buyer, eid, index=i) for i in range(3)]

    def claim(card, uid):
        return ex.confirm_claim_invite(pg, cipher, clock, token=card["token"], claimer_user_id=uid)

    def history(uid):
        return ex.list_my_wishes(pg, clock, user_id=uid, experience_id=eid)["items"][0]

    def preview(uid):
        return ex.preview_self_write_invite(pg, clock, token=last["token"], viewer_user_id=uid)

    def protected():
        return capacity_report(pg, cfg, clock)["protected"]

    buyer_seat = history(buyer)["my_seat_id"]
    ex.save_wish_draft(pg, cipher, clock, user_id=buyer, seat_id=buyer_seat, wish_text="购买者的草稿")
    early_end = paid_at + timedelta(days=7)
    assert_timing(claim(first, early), paid_at, early_end)
    early_seat = first["seat_id"]
    ex.save_wish_draft(pg, cipher, clock, user_id=early, seat_id=early_seat, wish_text="较早领取的草稿")
    clock.set(early_end - timedelta(seconds=1))
    assert history(early)["can_save_return_card"] and protected() == 4 * 52
    clock.set(early_end)
    assert not history(early)["can_save_return_card"] and protected() == 3 * 52
    assert not history(early)["write_window_active"] and history(buyer)["write_window_active"]
    assert ex.cleanup_expired_experience(pg, clock, experience_id=eid)["retry_at"] == buyer_end
    assert ex.get_or_init_draft(pg, cipher, clock, user_id=buyer, seat_id=buyer_seat)["current_wish"] == "购买者的草稿"

    received_at = buyer_end - timedelta(seconds=1)
    late_end = received_at + timedelta(days=7)
    clock.set(received_at)
    assert_timing(preview(late), received_at, buyer_end)
    assert_timing(claim(last, late), received_at, late_end)
    sid = last["seat_id"]
    who = {"user_id": late, "seat_id": sid}
    ex.save_wish_draft(pg, cipher, clock, **who, wish_text="刚领取的草稿")
    with pytest.raises(HTTPException) as duplicate:
        claim(unused, late)
    assert duplicate.value.status_code == 409

    clock.set(buyer_end)
    with pytest.raises(HTTPException) as closed:
        claim(unused, outsider)
    assert closed.value.status_code == 410
    assert not history(buyer)["write_window_active"]
    assert ex.cleanup_expired_experience(pg, clock, experience_id=eid) == {
        "purged_drafts": 1, "expired_invites": 1, "voided_notes": 1}
    assert protected() == 52
    assert_timing(history(late), buyer_end, late_end)
    assert history(late)["can_save_return_card"] and history(late)["write_window_active"]
    assert_timing(preview(late), buyer_end, late_end)
    replay = claim(last, late)
    assert replay["idempotent"]
    assert_timing(replay, buyer_end, late_end)
    denied = preview(outsider)
    assert denied["status"] == "ALREADY_CLAIMED"
    assert {"write_deadline_at", "seat_id", "recipient_label"}.isdisjoint(denied)
    with pytest.raises(HTTPException) as wrong_person:
        claim(last, outsider)
    assert wrong_person.value.status_code == 409
    with pytest.raises(HTTPException) as wrong_seat:
        ex.save_wish_draft(pg, cipher, clock, user_id=early, seat_id=sid, wish_text="无权覆盖")
    assert wrong_seat.value.status_code == 403
    with pg.transaction() as conn:
        rows = conn.execute("""SELECT run_after,payload_json FROM background_jobs
            WHERE job_type='EXPERIENCE_DEADLINE_CLEANUP' ORDER BY run_after""").fetchall()
        assert rows == [
            {"run_after": early_end, "payload_json": {"experience_id": eid, "seat_id": early_seat}},
            {"run_after": buyer_end, "payload_json": {"experience_id": eid}},
            {"run_after": late_end, "payload_json": {"experience_id": eid, "seat_id": sid}},
        ]

    clock.set(late_end - timedelta(seconds=1))
    draft = ex.get_or_init_draft(pg, cipher, clock, **who)
    assert_timing(draft, clock.now_utc(), late_end)
    assert draft["current_wish"] == "刚领取的草稿"
    seal_test_friend(pg, cfg, clock, late, last)
    assert protected() == 0
    clock.set(late_end)
    run_worker_cycle(pg, gateway, None, cfg, clock, worker_id="test", include_sms=False)
    assert history(late)["my_wish_status"] == "SEALED"
    assert history(late)["received_notes_count"] == history(buyer)["received_notes_count"] == 1
    assert not history(late)["write_window_active"]


def test_late_model_result_cannot_edit_after_personal_expiry(fixture):
    pg, gateway, cfg, clock, owner, _ = fixture
    uid, = friends(pg, cfg, clock, 1)
    cipher = cfg.build_cipher()
    eid = _buy_paid(pg, gateway, cfg, clock, owner)["experience_id"]
    card = invite_test_friend(pg, cfg, clock, owner["id"], eid)
    sid = card["seat_id"]
    ex.confirm_claim_invite(pg, cipher, clock, token=card["token"], claimer_user_id=uid)
    who = {"user_id": uid, "seat_id": sid}
    version = guide_test_wish(pg, cfg, clock, uid, sid)
    clock.advance(days=7, seconds=-1)

    class DelayedTone(MockAIGuideProvider):
        def rewrite_tone(self, **kwargs):
            clock.advance(seconds=1)
            return super().rewrite_tone(**kwargs)

    service = AIGuideService(pg, cipher, cfg, clock, provider=DelayedTone())
    with pytest.raises(HTTPException) as late:
        service.switch_tone_once(**who, request_id="delayed-tone", target_tone="gentle",
                                 observed_draft_version=version)
    assert late.value.status_code == 409
    expired = ex.get_or_init_draft(pg, cipher, clock, **who)
    assert expired["status"] == "EXPIRED" and "current_wish" not in expired
    with pytest.raises(HTTPException) as closed:
        ex.save_wish_draft(pg, cipher, clock, **who, wish_text="过期编辑", expected_draft_version=version)
    assert closed.value.status_code == 403
    with pg.transaction() as conn:
        assert conn.execute("SELECT draft_version FROM wish_drafts WHERE seat_id=%s", (sid,)).fetchone()["draft_version"] == version
        assert not conn.execute("SELECT id FROM ai_turns WHERE seat_id=%s AND role='AI_TONE_REWRITE'", (sid,)).fetchone()


def test_payment_under_previous_terms_never_receives_an_extension(fixture):
    pg, _, cfg, clock, owner, create = fixture
    order = create()
    paid_at = clock.now_utc()
    # A pending cashier opened under the earlier terms is confirmed after the change.
    with pg.transaction() as conn:
        assert conn.execute("""UPDATE orders SET after_sales_terms_version='HOPE_AFTERSALES_V3_2026'
            WHERE id=%s AND pay_status='UNPAID' RETURNING id""", (order["order_id"],)).fetchone()
    payload = _wx_paid(order, cfg, owner["openid"], paid_at)
    clock.advance(hours=5)
    result = confirm_payment_from_wx_payload(pg, cfg, clock, resource=payload)
    eid = result["experience_id"]
    deadline = paid_at + timedelta(hours=72)
    assert datetime.fromisoformat(result["write_deadline_at"]) == deadline
    uid, = friends(pg, cfg, clock, 1)
    card = invite_test_friend(pg, cfg, clock, owner["id"], eid)
    clock.set(deadline - timedelta(seconds=1))
    claim = ex.confirm_claim_invite(pg, cfg.build_cipher(), clock, token=card["token"], claimer_user_id=uid)
    assert_timing(claim, clock.now_utc(), deadline, days=None)
    assert confirm_payment_from_wx_payload(pg, cfg, clock, resource=payload)["idempotent"]
    clock.set(deadline)
    for person in (uid, owner["id"]):
        item = ex.list_my_wishes(pg, clock, user_id=person)["items"][0]
        assert not item["write_window_active"]
        assert_timing(item, deadline, deadline, days=None)
    with pg.transaction() as conn:
        assert conn.execute("""SELECT e.claim_write_days, s.write_deadline_at FROM experiences e
            JOIN seats s ON e.id=s.experience_id WHERE s.id=%s""", (card["seat_id"],)).fetchone() == {
                "claim_write_days": None, "write_deadline_at": None}
        assert conn.execute("""SELECT run_after FROM background_jobs
            WHERE job_type='EXPERIENCE_DEADLINE_CLEANUP'""").fetchall() == [{"run_after": deadline}]


@pytest.mark.parametrize("targeted", [True, False], ids=["seat", "experience"])
def test_operator_retries_only_due_recipient_cleanup(setup, targeted):
    state, client, clock, path = setup
    pg, cfg, gateway = state.hope_pg, state.hope_cfg, state.hope_pay_gw
    eid = int(path.split("/")[4])
    with pg.transaction() as conn:
        buyer = conn.execute("SELECT buyer_user_id FROM experiences WHERE id=%s", (eid,)).fetchone()["buyer_user_id"]
    uid, = friends(pg, cfg, clock, 1)
    card = invite_test_friend(pg, cfg, clock, buyer, eid)
    sid = card["seat_id"]
    cipher = cfg.build_cipher()
    ex.confirm_claim_invite(pg, cipher, clock, token=card["token"], claimer_user_id=uid)
    ex.save_wish_draft(pg, cipher, clock, user_id=uid, seat_id=sid, wish_text="到期应清理的草稿")
    deadline = clock.now_utc() + timedelta(days=7)
    key = f"deadline_cleanup:{eid}:seat:{sid}"
    with pg.transaction() as conn:
        assert conn.execute("""UPDATE background_jobs SET run_after=%s WHERE dedupe_key=%s
            AND run_after=%s RETURNING id""", (clock.now_utc(), key, deadline)).fetchone()
    run_worker_cycle(pg, gateway, None, cfg, clock, worker_id="early", include_sms=False)
    with pg.transaction() as conn:
        assert conn.execute("SELECT status,attempts,run_after FROM background_jobs WHERE dedupe_key=%s",
                            (key,)).fetchone() == {"status": "PENDING", "attempts": 0, "run_after": deadline}
        conn.execute("UPDATE background_jobs SET attempts=max_attempts,status='FAILED' WHERE dedupe_key=%s", (key,))
        others = conn.execute("SELECT * FROM background_jobs WHERE dedupe_key<>%s ORDER BY id", (key,)).fetchall()
    clock.set(deadline - timedelta(seconds=1))
    url = f"/api/hope/admin/experiences/{eid}/retry-expiry-cleanup"
    with closing(TestClient(client.app, base_url=cfg.public_base_url)) as admin:
        headers = _admin(admin, cfg)
        assert admin.post(url, params={"seat_id": sid}, headers=headers).status_code == 409
        clock.set(deadline)
        assert run_operational_alert_scan(pg, cfg, clock)["observed"] >= 1
        with pg.transaction() as conn:
            assert conn.execute("""SELECT present FROM hope_financial_watch
                WHERE signal='EXPIRY_CLEANUP'""").fetchone()["present"]
        assert admin.post(url, params={"seat_id": sid + 1}, headers=headers).status_code == 404
        params = {"seat_id": sid} if targeted else {}
        assert admin.post(url, params=params, headers=headers).json() == {"status": "PENDING", "requeued": True}
        assert admin.post(url, params=params, headers=headers).json() == {"status": "PENDING", "requeued": False}
    with pg.transaction() as conn:
        assert conn.execute("SELECT * FROM background_jobs WHERE dedupe_key<>%s ORDER BY id", (key,)).fetchall() == others
    run_worker_cycle(pg, gateway, None, cfg, clock, worker_id="due", include_sms=False)
    with pg.transaction() as conn:
        assert conn.execute("SELECT status FROM background_jobs WHERE dedupe_key=%s", (key,)).fetchone()["status"] == "SUCCEEDED"
        assert conn.execute("SELECT status,current_wish_encrypted FROM wish_drafts WHERE seat_id=%s",
                            (sid,)).fetchone() == {"status": "EXPIRED_PURGED", "current_wish_encrypted": ""}
        assert conn.execute("SELECT status FROM background_jobs WHERE dedupe_key=%s",
                            (f"deadline_cleanup:{eid}",)).fetchone()["status"] == "PENDING"
