"""Receipt-bound invite identity, original holder navigation; local mock channels only."""
import os
from datetime import datetime

import pytest

from app.hope import experiences as ex
from app.hope.clock import BJ_TZ
from app.hope.orders import create_order, confirm_payment_from_wx_payload
from tests.pg_test_helper import guide_test_wish, seal_test_buyer
from tests.test_hope_frontend_receipts import user, buy
from tests.test_hope_h5_browser_smoke import local_browser_server
from tests.test_hope_m2_commerce import _wx_paid_payload

pytestmark = pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="requires isolated local Chromium")


def invite(state, clock, buyer, exp, recipient):
    pg, cipher = state.hope_pg, state.hope_cfg.build_cipher()
    seat = next(s for s in ex.list_sent_seats(pg, clock, buyer_user_id=buyer["id"], experience_id=exp)["seats"] if s["available"])
    return ex.create_self_write_invite(pg, cipher, clock, buyer_user_id=buyer["id"], seat_id=seat["seat_id"],
        sender_display_name="合成赠礼人", recipient_label=recipient, attached_note_body="这是私密合成祝愿",
        expected_seat_version=seat["seat_version"], confirmed_explicitly=True)


def three_invites(state, clock):
    owner = user(state, clock, "identity-buyer")
    order = create_order(state.hope_pg, state.hope_pay_gw, state.hope_cfg, clock,
                         buyer_user_id=owner["id"], buyer_openid=owner["openid"], entry_source="ORGANIC",
                         seat_count=4, unlock_date_str="2027-12-24", checkout_intent="identity-multi",
                         agreed_after_sales=True)
    exp = confirm_payment_from_wx_payload(state.hope_pg, state.hope_cfg, clock,
        resource=_wx_paid_payload(order, state.hope_cfg, owner["openid"], clock.now_bj()))["experience_id"]
    cards = [invite(state, clock, owner, exp, label) for label in ("小李", "小李", "独名")]
    return owner, exp, cards


def friend_seal(state, clock, receiver, card, signature, claim=True):
    pg, cfg = state.hope_pg, state.hope_cfg
    cipher = cfg.build_cipher()
    if claim:
        ex.confirm_claim_invite(pg, cipher, clock, token=card["token"], claimer_user_id=receiver["id"],
                                claimer_display_name=signature)
        version = guide_test_wish(pg, cfg, clock, receiver["id"], card["seat_id"])
    else:
        from tests.pg_test_helper import observed_draft_version
        version = observed_draft_version(pg, card["seat_id"])
    rr = ex.save_reply(pg, cipher, clock, seat_id=card["seat_id"], user_id=receiver["id"], invite_id=card["invite_id"],
        expected_reply_version=0, expected_draft_version=version, body=f"合成回赠邀请 {card['invite_id']}", signature=signature)
    ex.confirm_seal_wish(pg, cipher, clock, seat_id=card["seat_id"], user_id=receiver["id"], expected_draft_version=version,
        expected_invite_id=card["invite_id"], expected_reply_version=rr["reply_version"], confirmed_explicitly=True)


def test_same_name_management_uses_real_invitation_not_seat_number():
    with local_browser_server() as (clock, run):
        s = run.app.state
        owner, exp, cards = three_invites(s, clock)
        # Reissue one card first, so actual invitation identifiers deliberately
        # differ from seat numbers or list indices. The visible ID must be the
        # new active invitation, not its revoked predecessor.
        ex.revoke_self_write_invite(s.hope_pg, clock, buyer_user_id=owner["id"], seat_id=cards[0]["seat_id"],
            expected_seat_version=next(s0["seat_version"] for s0 in ex.list_sent_seats(s.hope_pg,clock,buyer_user_id=owner["id"],experience_id=exp)["seats"] if s0["seat_id"]==cards[0]["seat_id"]))
        cards[0] = invite(s, clock, owner, exp, "小李")
        run("hope_frontend_invite_identity.cjs", HOPE_IDENTITY_MODE="manage", HOPE_EXP=str(exp))
        rows = ex.list_sent_seats(s.hope_pg, clock, buyer_user_id=owner["id"], experience_id=exp)["seats"]
        assert rows[0]["invite_id"] == cards[0]["invite_id"] and rows[0]["active_invite_token"]
        assert rows[1]["available"] and rows[1]["invite_id"] is None
        assert rows[2]["invite_id"] == cards[2]["invite_id"] and rows[2]["active_invite_token"]


def test_same_name_letters_select_and_read_exact_authorized_note():
    with local_browser_server() as (clock, run):
        s = run.app.state
        owner, exp, cards = three_invites(s, clock)
        seal_test_buyer(s.hope_pg, s.hope_cfg, clock, owner["id"], exp)
        for i, (card, signature) in enumerate(zip(cards, ("小李", "小李", "独名"))):
            receiver = user(s, clock, f"identity-friend-{i}")
            friend_seal(s, clock, receiver, card, signature)
        clock.set(datetime(2027,12,24,9,tzinfo=BJ_TZ))
        run("hope_frontend_invite_identity.cjs", HOPE_IDENTITY_MODE="letters", HOPE_EXP=str(exp))
        # Browser must have read exactly the two same-name records, not the unique one.
        notes = ex.open_experience_items(s.hope_pg, s.hope_cfg.build_cipher(), clock, user_id=owner["id"], experience_id=exp)["received_notes"]
        assert {n["invite_id"] for n in notes if n["read"]} == {cards[0]["invite_id"],cards[1]["invite_id"]}


def test_original_recipient_reopens_only_the_correct_record_and_real_state():
    with local_browser_server() as (clock, run):
        s = run.app.state
        owner=user(s,clock,"resume-buyer")
        receiver=user(s,clock,"resume-friend")
        exp=buy(s,clock,owner)
        card=invite(s,clock,owner,exp,"合成收礼人")
        # This recipient owns a separate paid record. The original invitation
        # must never route them to that order or the general archive.
        other_exp=buy(s,clock,receiver)
        seal_test_buyer(s.hope_pg,s.hope_cfg,clock,receiver["id"],other_exp)
        env = {"HOPE_EXP":str(exp),"HOPE_INV":card["token"],"HOPE_SEAT":str(card["seat_id"]),
               "HOPE_INV_ID":str(card["invite_id"]),"HOPE_OTHER":str(other_exp)}
        # Actual normal unclaimed invitation UI + explicit free claim.
        run("hope_frontend_invite_identity.cjs", HOPE_IDENTITY_MODE="claim", **env)
        guide_test_wish(s.hope_pg,s.hope_cfg,clock,receiver["id"],card["seat_id"])
        run("hope_frontend_invite_identity.cjs", HOPE_IDENTITY_MODE="editing", **env)
        run("hope_frontend_invite_identity.cjs", HOPE_IDENTITY_MODE="unauthorized", **env)
        run("hope_frontend_invite_identity.cjs", HOPE_IDENTITY_MODE="mismatch", **env)
        run("hope_frontend_invite_identity.cjs", HOPE_IDENTITY_MODE="identity-switch", **env)
        friend_seal(s,clock,receiver,card,"合成落款",claim=False)
        run("hope_frontend_invite_identity.cjs", HOPE_IDENTITY_MODE="waiting", **env)
        clock.set(datetime(2027,12,24,9,tzinfo=BJ_TZ))
        run("hope_frontend_invite_identity.cjs", HOPE_IDENTITY_MODE="open-first", **env)
        run("hope_frontend_invite_identity.cjs", HOPE_IDENTITY_MODE="open-repeat", **env)


def test_original_recipient_expired_unfinished_shows_no_open_or_edit_actions():
    with local_browser_server() as (clock, run):
        s=run.app.state
        owner=user(s,clock,"resume-buyer")
        receiver=user(s,clock,"resume-friend")
        exp=buy(s,clock,owner)
        card=invite(s,clock,owner,exp,"合成收礼人")
        ex.confirm_claim_invite(s.hope_pg,s.hope_cfg.build_cipher(),clock,token=card["token"],
                                claimer_user_id=receiver["id"],claimer_display_name="合成收礼人")
        for now in (datetime(2026,12,28,9,tzinfo=BJ_TZ),datetime(2027,12,24,9,tzinfo=BJ_TZ)):
            clock.set(now)
            run("hope_frontend_invite_identity.cjs", HOPE_IDENTITY_MODE="expired",HOPE_EXP=str(exp),
                HOPE_INV=card["token"],HOPE_SEAT=str(card["seat_id"]),HOPE_INV_ID=str(card["invite_id"]))
