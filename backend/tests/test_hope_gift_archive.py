"""Gift-only receipts use their own seats, dates, inboxes and private data."""
from dataclasses import replace
from datetime import datetime, timedelta
import os

from fastapi import HTTPException
import pytest

from app.hope import experiences as ex
from app.hope.ai_capacity import commitments
from app.hope.auth import resolve_or_create_user
from app.hope.clock import BJ_TZ, anniversary
from app.hope.config import AFTER_SALES_TERMS_VERSION, ATTEMPTS_PER_PERSON
from app.hope.orders import confirm_payment_from_wx_payload, create_order
from app.hope.sms import MockSmsProvider, SmsReminderService
from app.hope.wechat_reminder import WechatReminders
from tests.pg_test_helper import complete_test_erasure, invite_test_friend, seal_test_buyer, seal_test_friend
from test_hope_desk import _settle
from test_hope_final_checkout import fixture as fixture
from test_hope_h5_browser_smoke import local_browser_server
from test_hope_refund_access import approve
from test_hope_review_regressions import _wx_paid


def paid(pg, gateway, cfg, clock, owner, intent, count, *, gifts=True):
    assert cfg.mock_mode
    order = create_order(
        pg, gateway, cfg, clock, buyer_user_id=owner["id"], buyer_openid=owner["openid"],
        seat_count=count, unlock_date_str=anniversary(clock.now_utc()).isoformat(),
        checkout_intent=intent, agreed_after_sales=True, gift_only=gifts,
        entry_source="RENEWAL" if gifts else "ORGANIC",
    )
    assert order["amount_fen"] == count * 500
    receipt = confirm_payment_from_wx_payload(
        pg, cfg, clock, resource=_wx_paid(order, cfg, owner["openid"], clock.now_bj()),
    )
    assert receipt["pay_status"] == "PAID"
    return receipt["experience_id"], order["out_trade_no"]


def user(pg, cfg, clock, name):
    with pg.transaction() as conn:
        return resolve_or_create_user(conn, cfg, openid=name, now=clock.now_utc())


def claim(pg, cfg, clock, recipient, card):
    return ex.confirm_claim_invite(
        pg, cfg.build_cipher(), clock, token=card["token"], claimer_user_id=recipient,
        accepted_terms=AFTER_SALES_TERMS_VERSION,
    )


def archive(pg, clock, uid, eid):
    return ex.list_my_wishes(pg, clock, user_id=uid, experience_id=eid)["items"][0]


def test_shared_gift_balance_uses_earliest_deadline_and_survives_paging(fixture):
    pg, gateway, cfg, clock, buyer, _ = fixture
    uid = buyer["id"]
    first, _ = paid(pg, gateway, cfg, clock, buyer, "first", 2, gifts=False)
    clock.advance(days=1)
    extra, _ = paid(pg, gateway, cfg, clock, buyer, "extra", 3)
    friend = user(pg, cfg, clock, "other-buyer")
    personal, _ = paid(pg, gateway, cfg, clock, friend, "other-personal", 2, gifts=False)

    def combined(anchor):
        return ex.list_sent_seats(pg, clock, buyer_user_id=uid, experience_id=anchor, all_gifts=True)

    original = ex.list_sent_seats(pg, clock, buyer_user_id=uid, experience_id=first)
    purchased = ex.list_sent_seats(pg, clock, buyer_user_id=uid, experience_id=extra)
    assert original["available_count"] == 1 and purchased["available_count"] == len(purchased["seats"]) == 3
    dates = ("write_deadline_at", "unlock_date", "claim_write_days")
    for query in ({"offset": 0, "limit": 1}, {"offset": 1, "limit": 1}, {"offset": 2, "limit": 1},
                  {"experience_id": first}, {"experience_id": extra}, {"purchase": "gift"}):
        home = ex.list_my_wishes(pg, clock, user_id=uid, **query)
        assert home["available_gift_count"] == 4
        assert home["next_gift"] == {k: original[k] for k in dates}
    current = combined(extra)
    assert current["available_count"] == 4
    selected, = current["seats"]
    assert selected["experience_id"] == first and selected["available"]
    assert all(current[k] == selected[k] == original[k] for k in dates)
    issued = invite_test_friend(pg, cfg, clock, uid, first)
    current = combined(first)
    assert current["available_count"] == 3
    prior, selected = current["seats"]
    assert prior["active_invite_token"] == issued["token"] and not prior["available"]
    assert selected["experience_id"] == extra and selected["available"]
    assert all(prior[k] == original[k] and selected[k] == current[k] == purchased[k] for k in dates)
    claim(pg, cfg, clock, friend["id"], issued)
    scoped = ex.list_my_wishes(pg, clock, user_id=uid, experience_id=first)
    assert scoped["items"][0]["available_count"] == 0 and scoped["available_gift_count"] == 3
    assert scoped["next_gift"] == {k: purchased[k] for k in dates}
    received = ex.list_my_wishes(pg, clock, user_id=friend["id"], experience_id=first)
    assert received["available_gift_count"] == 1 and not received["items"][0]["available_count"]
    with pytest.raises(HTTPException) as denied:
        ex.list_sent_seats(pg, clock, buyer_user_id=friend["id"], experience_id=first, all_gifts=True)
    assert denied.value.status_code == 403
    with pytest.raises(HTTPException) as denied:
        combined(personal)
    assert denied.value.status_code == 403

    pending = invite_test_friend(pg, cfg, clock, uid, extra)
    assert combined(first)["available_count"] == 2
    clock.advance(days=30)
    for cleanup in (False, True):
        if cleanup:
            ex.cleanup_expired_experience(pg, clock, experience_id=extra)
        expired = combined(first)
        assert expired["available_count"] == 0 and expired["write_window_ended"]
        assert [s["invite_id"] for s in expired["seats"]] == [issued["invite_id"], pending["invite_id"]]
        assert all(not s["available"] and not s["active_invite_token"] for s in expired["seats"])
        home = ex.list_my_wishes(pg, clock, user_id=uid)
        assert home["available_gift_count"] == 0 and home["next_gift"] is None


def test_unused_gifts_leave_the_balance_only_when_their_own_refund_clears(fixture):
    pg, gateway, cfg, clock, buyer, _ = fixture
    first, _ = paid(pg, gateway, cfg, clock, buyer, "first", 2, gifts=False)
    extra, number = paid(pg, gateway, cfg, clock, buyer, "extra", 3)
    approve(fixture, number, 1500)
    for expected in (4, 1):
        if expected == 1:
            _settle(fixture)
        home = ex.list_my_wishes(pg, clock, user_id=buyer["id"], experience_id=extra)
        sent = ex.list_sent_seats(pg, clock, buyer_user_id=buyer["id"], experience_id=extra, all_gifts=True)
        assert home["available_gift_count"] == sent["available_count"] == expected
        assert [s["experience_id"] for s in sent["seats"]] == [first]


def test_five_hundred_gifts_are_real_friend_seats_without_a_buyer_entitlement(fixture):
    pg, gateway, cfg, clock, buyer, _ = fixture
    cfg = replace(cfg, ai_day_attempt_budget=504 * ATTEMPTS_PER_PERSON)
    uid = buyer["id"]
    initial, _ = paid(pg, gateway, cfg, clock, buyer, "personal", 2, gifts=False)
    eid, _ = paid(pg, gateway, cfg, clock, buyer, "five-hundred", 500)
    friend = user(pg, cfg, clock, "friend-without-own-purchase")
    home = ex.list_my_wishes(pg, clock, user_id=uid, purchase="all")
    assert home["has_paid_order"]
    sent, personal = home["items"]
    assert personal["experience_id"] == initial and not personal["gift_only"]
    assert sent["experience_id"] == eid and sent["gift_only"] and sent["is_buyer"]
    assert home["available_gift_count"] == 501
    combined = ex.list_sent_seats(pg, clock, buyer_user_id=uid, experience_id=eid, all_gifts=True)
    assert combined["available_count"] == 501 and len(combined["seats"]) == 1
    assert combined["seats"][0]["experience_id"] == initial
    assert sent["my_seat_id"] is None and sent["my_wish_status"] == "NONE"
    assert not sent["has_unlockable_content"] and sent["available_count"] == 500
    book = ex.list_sent_seats(pg, clock, buyer_user_id=uid, experience_id=eid)
    assert book["gift_only"] and len(book["seats"]) == book["available_count"] == 500
    assert [s["display_label"] for s in book["seats"]] == [f"朋友 {i}" for i in range(1, 501)]
    with pg.transaction() as conn:
        assert commitments(conn, clock.now_utc())["protected"] == 502 * ATTEMPTS_PER_PERSON
        assert not conn.execute("SELECT 1 FROM seats WHERE experience_id=%s AND role='BUYER'", (eid,)).fetchone()
    first, last = [invite_test_friend(pg, cfg, clock, uid, eid, index=i) for i in (0, 499)]
    with pytest.raises(HTTPException) as denied:
        claim(pg, cfg, clock, uid, last)
    assert denied.value.status_code == 409
    assert claim(pg, cfg, clock, friend["id"], last)["seat_id"] == book["seats"][-1]["seat_id"]
    assert claim(pg, cfg, clock, friend["id"], last)["idempotent"]
    with pytest.raises(HTTPException, match="每人每单"):
        claim(pg, cfg, clock, friend["id"], first)
    with pytest.raises(HTTPException) as private:
        ex.get_or_init_draft(pg, cfg.build_cipher(), clock, user_id=uid, seat_id=last["seat_id"])
    assert private.value.status_code == 403
    updated = ex.list_sent_seats(pg, clock, buyer_user_id=uid, experience_id=eid)
    assert updated["available_count"] == 498 and updated["seats"][0]["active_invite_token"] == first["token"]
    assert updated["seats"][-1]["invite_id"] == last["invite_id"] and not updated["seats"][-1]["active_invite_token"]
    received = ex.list_my_wishes(pg, clock, user_id=friend["id"], purchase="all")
    assert not received["has_paid_order"] and received["items"][0]["my_wish_status"] == "EDITING"
    own, _ = paid(pg, gateway, cfg, clock, friend, "first-as-buyer", 2, gifts=False)
    assert archive(pg, clock, friend["id"], own)["my_seat_id"]


def test_first_invitation_and_gift_only_replies_open_on_their_own_anniversaries(fixture):
    pg, gateway, cfg, clock, buyer, _ = fixture
    uid, cipher = buyer["id"], cfg.build_cipher()
    friend = user(pg, cfg, clock, "same-friend")["id"]
    first, _ = paid(pg, gateway, cfg, clock, buyer, "initial", 2, gifts=False)
    original = seal_test_buyer(pg, cfg, clock, uid, first)
    card = invite_test_friend(pg, cfg, clock, uid, first, body="第一次送出")
    claim(pg, cfg, clock, friend, card)
    seal_test_friend(pg, cfg, clock, friend, card, body="第一封回信")
    clock.advance(days=31)
    gift, _ = paid(pg, gateway, cfg, clock, buyer, "after-deadline", 1)
    card = invite_test_friend(pg, cfg, clock, uid, gift, body="第二次送出")
    wx = WechatReminders(pg, cfg, clock)
    with pytest.raises(HTTPException, match="没有待开封"):
        wx.inspect(uid, gift, buyer["openid"])
    clock.advance(days=29)
    claimed = claim(pg, cfg, clock, friend, card)
    assert datetime.fromisoformat(claimed["write_deadline_at"]) == clock.now_utc() + timedelta(days=7)
    clock.advance(days=2)
    ex.cleanup_expired_experience(pg, clock, experience_id=gift)
    seal_test_friend(pg, cfg, clock, friend, card, body="第二封回信")
    row = archive(pg, clock, uid, gift)
    assert not row["write_window_active"] and row["has_unlockable_content"] and row["received_notes_count"] == 1
    assert row["my_seat_id"] is None and row["sealed_wish_id"] is None
    assert row["can_share_reminder_card"] and not row["is_unlocked"]
    assert wx.inspect(uid, gift, buyer["openid"])["status"] == "OFF"
    provider = MockSmsProvider()
    sms = SmsReminderService(pg, cipher, cfg, clock, provider=provider)
    for eid in (first, gift):
        phone = "13811112222"
        sms.request_verification_code(user_id=uid, phone=phone, experience_id=eid)
        sms.subscribe_unlock_reminder(user_id=uid, experience_id=eid, phone=phone, code=provider.sent_codes[phone])
        clock.advance(minutes=2)
    sms.cancel_unlock_reminder(user_id=uid, experience_id=gift)
    assert archive(pg, clock, uid, first)["sms_reminder_status"] == "ACTIVE"
    assert archive(pg, clock, uid, gift)["sms_reminder_status"] == "CANCELLED"
    complete_test_erasure(pg, clock, uid, gift)
    clock.set(datetime(2027, 12, 24, tzinfo=BJ_TZ))
    assert ex.open_my_wish(pg, cipher, clock, user_id=uid, sealed_wish_id=original["sealed_wish_id"])["final_wish"]
    first_note, = ex.open_experience_items(pg, cipher, clock, user_id=uid, experience_id=first)["received_notes"]
    with pytest.raises(HTTPException) as early:
        ex.open_experience_items(pg, cipher, clock, user_id=uid, experience_id=gift)
    assert early.value.status_code == 403
    clock.advance(days=31)
    with pytest.raises(HTTPException) as crossed:
        ex.read_letter(pg, cipher, clock, user_id=uid, experience_id=gift, note_id=first_note["note_id"])
    assert crossed.value.status_code == 404
    for eid, recipient, text in ((first, uid, "第一封回信"), (gift, uid, "第二封回信"), (gift, friend, "第二次送出")):
        note, = ex.open_experience_items(pg, cipher, clock, user_id=recipient, experience_id=eid)["received_notes"]
        assert not note["read"]
        assert ex.read_letter(pg, cipher, clock, user_id=recipient, experience_id=eid, note_id=note["note_id"])["body"] == text


@pytest.mark.parametrize("claimed", [False, True])
def test_refunding_gift_only_order_does_not_affect_initial_seats_or_other_invitations(fixture, claimed):
    pg, gateway, cfg, clock, buyer, _ = fixture
    uid = buyer["id"]
    first, _ = paid(pg, gateway, cfg, clock, buyer, "initial", 2, gifts=False)
    original = invite_test_friend(pg, cfg, clock, uid, first)
    eid, number = paid(pg, gateway, cfg, clock, buyer, "gift-only", 2)
    friend = user(pg, cfg, clock, "receiver")["id"]
    unclaimed = invite_test_friend(pg, cfg, clock, uid, eid)
    other = invite_test_friend(pg, cfg, clock, uid, eid, index=1)
    approve(fixture, number, 1000)
    if claimed:
        claim(pg, cfg, clock, friend, other)
    _settle(fixture)
    with pg.transaction() as conn:
        assert commitments(conn, clock.now_utc())["protected"] == (2 + int(claimed)) * ATTEMPTS_PER_PERSON
    assert ex.preview_self_write_invite(pg, clock, token=unclaimed["token"], viewer_user_id=friend)["status"] == "REVOKED"
    assert ex.preview_self_write_invite(pg, clock, token=original["token"], viewer_user_id=friend)["status"] == "CLAIMABLE"
    assert archive(pg, clock, uid, first)["my_wish_status"] == "EDITING"
    assert not archive(pg, clock, uid, eid)["available_count"]
    if claimed:
        seal_test_friend(pg, cfg, clock, friend, other)
        assert archive(pg, clock, uid, eid)["received_notes_count"] == 1
    else:
        assert archive(pg, clock, uid, eid)["service_ended"]


@pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="requires local Chromium")
def test_card_created_from_newer_purchase_uses_earliest_gift_and_refreshes_both_balances():
    with local_browser_server() as (clock, run):
        state = run.app.state
        pg, gateway, cfg = state.hope_pg, state.hope_pay_gw, state.hope_cfg
        buyer = user(pg, cfg, clock, "gift-archive-sender")
        first, _ = paid(pg, gateway, cfg, clock, buyer, "first", 2, gifts=False)
        clock.advance(days=1)
        additional, _ = paid(pg, gateway, cfg, clock, buyer, "additional", 3)
        run("hope_gift_archive.cjs", PHASE="combined")
        assert archive(pg, clock, buyer["id"], first)["available_count"] == 0
        assert archive(pg, clock, buyer["id"], additional)["available_count"] == 3
        with pg.transaction() as conn:
            assert conn.execute("SELECT experience_id,status FROM seat_invites").fetchall() == [
                {"experience_id": first, "status": "ACTIVE"}]
            assert conn.execute("SELECT count(*) AS n FROM orders").fetchone()["n"] == 2


@pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="requires local Chromium")
def test_pure_gifts_have_a_sent_record_and_a_letter_instead_of_a_new_wish():
    with local_browser_server(ai_day_attempt_budget=504 * ATTEMPTS_PER_PERSON) as (clock, run):
        state = run.app.state
        pg, gateway, cfg = state.hope_pg, state.hope_pay_gw, state.hope_cfg
        buyer = user(pg, cfg, clock, "gift-archive-sender")
        friend = user(pg, cfg, clock, "gift-archive-friend")
        paid(pg, gateway, cfg, clock, buyer, "first", 2, gifts=False)
        eid, _ = paid(pg, gateway, cfg, clock, buyer, "one-gift", 1)
        sent = invite_test_friend(pg, cfg, clock, buyer["id"], eid)
        claim(pg, cfg, clock, friend["id"], sent)
        seal_test_friend(pg, cfg, clock, friend["id"], sent, body="愿我们明年再相聚")
        paid(pg, gateway, cfg, clock, buyer, "more-gifts", 500)
        run("hope_gift_archive.cjs", PHASE="sent")
        clock.set(datetime(2027, 12, 24, tzinfo=BJ_TZ))
        run("hope_gift_archive.cjs", PHASE="open")
        with pg.transaction() as conn:
            assert conn.execute("SELECT count(*) AS n FROM orders").fetchone()["n"] == 3
            assert not conn.execute("SELECT 1 FROM wish_drafts WHERE owner_user_id=%s", (buyer["id"],)).fetchone()
