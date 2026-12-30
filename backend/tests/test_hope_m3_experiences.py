from __future__ import annotations

import threading
from datetime import datetime

from contextlib import contextmanager

import pytest
from fastapi import HTTPException

from app.hope.auth import resolve_or_create_user
from app.hope.clock import BJ_TZ, Clock
from app.hope.experiences import (
    can_save_return_card, cleanup_expired_experience, confirm_claim_invite, confirm_seal_wish,
    create_self_write_invite, list_my_wishes, list_sent_seats, open_experience_items, open_my_wish,
    preview_self_write_invite, read_letter, save_reply, save_wish_draft,
)
from tests.pg_test_helper import (
    complete_test_erasure, guide_test_wish, invite_test_friend, seal_test_buyer, seal_test_friend,
)
from tests.test_hope_m4_ai_sms_ops import _buy_paid
from app.hope.pg import PgDatabase
from app.wechat_pay import WeChatPayGateway
from tests.pg_test_helper import isolated_test_schema, make_test_hope_settings, observed_draft_version


@contextmanager
def _setup(start_bj: datetime, *, migrations_dir=None):
    with isolated_test_schema() as dsn:
        clock = Clock(start_bj)
        cfg = make_test_hope_settings(dsn)
        pg = PgDatabase(cfg, clock=clock, migrations_dir=migrations_dir)
        pay_gw = WeChatPayGateway(cfg.base)
        cipher = cfg.build_cipher()
        try:
            yield pg, pay_gw, cfg, cipher, clock
        finally:
            pg.close()


def test_async_two_person_journey_and_isolation():
    """Two independent wishes and a pair of letters unlocked on the same anniversary."""
    start = datetime(2026, 12, 24, 21, 30, 0, tzinfo=BJ_TZ)
    with _setup(start) as (pg, pay_gw, cfg, cipher, clock):
        with pg.transaction("api") as conn:
            xiaolin = resolve_or_create_user(conn, cfg, openid="wx_xiaolin", now=clock.now_utc())
            aning = resolve_or_create_user(conn, cfg, openid="wx_aning", now=clock.now_utc())
            stranger = resolve_or_create_user(conn, cfg, openid="wx_stranger", now=clock.now_utc())

        paid = _buy_paid(pg, pay_gw, cfg, clock, xiaolin)
        exp_id = paid["experience_id"]

        # Xiaolin checks sent seats -> 1 companion seat, unused
        sent = list_sent_seats(pg, clock, buyer_user_id=xiaolin["id"], experience_id=exp_id)
        assert len(sent["seats"]) == 1
        assert sent["seats"][0]["usage_status"] == "可邀请"
        comp_seat_id = sent["seats"][0]["seat_id"]

        # Xiaolin creates invite with attached sealed note
        inv = create_self_write_invite(
            pg, cipher, clock,
            buyer_user_id=xiaolin["id"], seat_id=comp_seat_id,
            sender_display_name="小林", recipient_label="阿宁",
            buyer_private_memo="备注仅自己看",
            attached_note_body="等你第一次登台，我坐第一排",
            expected_seat_version=sent["seats"][0]["seat_version"], confirmed_explicitly=True,
        )
        assert inv["seat_id"] == comp_seat_id

        my_lin = list_my_wishes(pg, clock, user_id=xiaolin["id"])
        lin_seat_id = my_lin["items"][0]["my_seat_id"]
        guide_test_wish(pg, cfg, clock, xiaolin["id"], lin_seat_id)
        save_wish_draft(pg, cipher, clock, user_id=xiaolin["id"], seat_id=lin_seat_id, wish_text="明年和妈妈去看一次海")
        lin_seal = confirm_seal_wish(pg, cipher, clock, user_id=xiaolin["id"], seat_id=lin_seat_id, confirmed_explicitly=True, expected_draft_version=observed_draft_version(pg, lin_seat_id))
        assert lin_seal["ticket_no"].startswith("HOPE-")
        assert "看一次海" not in str(lin_seal)  # Commemorative ticket NEVER leaks wish body!

        # Sealed wish CANNOT be opened early or modified!
        with pytest.raises(HTTPException) as e_early:
            open_my_wish(pg, cipher, clock, user_id=xiaolin["id"], sealed_wish_id=lin_seal["sealed_wish_id"])
        assert e_early.value.status_code == 403
        with pytest.raises(HTTPException) as e_mod:
            save_wish_draft(pg, cipher, clock, user_id=xiaolin["id"], seat_id=lin_seat_id, wish_text="改稿")
        assert e_mod.value.status_code == 409

        # The invitation preview reveals neither the message nor private memo.
        clock.set(datetime(2026, 12, 25, 12, 0, 0, tzinfo=BJ_TZ))
        prev = preview_self_write_invite(pg, clock, token=inv["token"], viewer_user_id=aning["id"])
        assert prev["status"] == "CLAIMABLE"
        assert "第一排" not in str(prev)  # Preview NEVER leaks note body!

        assert "备注仅自己看" not in str(prev)
        claimed = confirm_claim_invite(pg, cipher, clock, token=inv["token"], claimer_user_id=aning["id"], claimer_display_name="阿宁")
        assert claimed["seat_id"] == comp_seat_id
        # Until both letters are sealed the recipient has no readable letter.
        assert list_my_wishes(pg, clock, user_id=aning["id"])["items"][0]["received_notes_count"] == 0
        sent2 = list_sent_seats(pg, clock, buyer_user_id=xiaolin["id"], experience_id=exp_id)
        seat_view = sent2["seats"][0]
        assert seat_view["usage_status"] == "已领取"
        assert set(seat_view.keys()) == {
            "seat_id", "seat_index", "display_label", "buyer_private_memo",
            "mode", "usage_status", "is_used", "write_window_ended",
            "unlock_date", "active_invite_token", "seat_version", "invite_id", "available",
        }

        assert not seat_view["available"] and not seat_view["active_invite_token"]
        guide_test_wish(pg, cfg, clock, aning["id"], claimed["seat_id"])
        save_wish_draft(pg, cipher, clock, user_id=aning["id"], seat_id=claimed["seat_id"], wish_text="完成人生第一次个人演出")
        version = observed_draft_version(pg, claimed["seat_id"])
        reply = save_reply(pg, cipher, clock, user_id=aning["id"], seat_id=claimed["seat_id"],
                           expected_draft_version=version, expected_reply_version=0, invite_id=inv["invite_id"],
                           body="谢谢你一直鼓励我！", signature="阿宁")
        aning_seal = confirm_seal_wish(
            pg, cipher, clock, user_id=aning["id"], seat_id=claimed["seat_id"], confirmed_explicitly=True,
            expected_draft_version=version, expected_reply_version=reply["reply_version"],
            expected_invite_id=inv["invite_id"],
        )
        assert list_sent_seats(pg, clock, buyer_user_id=xiaolin["id"], experience_id=exp_id)["seats"][0] == seat_view

        # Jump to 2027-12-23 23:59:59 BJ -> still locked!
        clock.set(datetime(2027, 12, 23, 23, 59, 59, tzinfo=BJ_TZ))
        with pytest.raises(HTTPException):
            open_my_wish(pg, cipher, clock, user_id=aning["id"], sealed_wish_id=aning_seal["sealed_wish_id"])

        # Jump to 2027-12-24 00:00:00 BJ -> UNLOCKED!
        clock.set(datetime(2027, 12, 24, 0, 0, 0, tzinfo=BJ_TZ))

        def read_received(uid, items):
            note = items["received_notes"][0]
            assert "body" not in note
            return read_letter(pg, cipher, clock, experience_id=exp_id, user_id=uid, note_id=note["note_id"])["body"]

        aning_opened = open_my_wish(pg, cipher, clock, user_id=aning["id"], sealed_wish_id=aning_seal["sealed_wish_id"])
        assert aning_opened["stage"] == "OPENED"
        assert aning_opened["first_open"] is True
        repeat = open_my_wish(pg, cipher, clock, user_id=aning["id"], sealed_wish_id=aning_seal["sealed_wish_id"])
        assert repeat["first_open"] is False and repeat["final_wish"] == aning_opened["final_wish"]
        assert "revisit_status" not in aning_opened
        assert aning_opened["final_wish"] == "完成人生第一次个人演出"

        aning_items = open_experience_items(pg, cipher, clock, user_id=aning["id"], experience_id=exp_id)
        assert len(aning_items["received_notes"]) == 1
        assert read_received(aning["id"], aning_items) == "等你第一次登台，我坐第一排"

        lin_opened = open_my_wish(pg, cipher, clock, user_id=xiaolin["id"], sealed_wish_id=lin_seal["sealed_wish_id"])
        assert lin_opened["final_wish"] == "明年和妈妈去看一次海"
        lin_items = open_experience_items(pg, cipher, clock, user_id=xiaolin["id"], experience_id=exp_id)
        assert read_received(xiaolin["id"], lin_items) == "谢谢你一直鼓励我！"
        with pytest.raises(HTTPException) as e_cross:
            open_my_wish(pg, cipher, clock, user_id=xiaolin["id"], sealed_wish_id=aning_seal["sealed_wish_id"])
        assert e_cross.value.status_code == 404

        # Stranger scanning ticket sees ZERO items!
        assert list_my_wishes(pg, clock, user_id=stranger["id"])["items"] == []

        # Reopening preserves the original. There is no follow-up record to edit.
        lin_opened2 = open_my_wish(pg, cipher, clock, user_id=xiaolin["id"], sealed_wish_id=lin_seal["sealed_wish_id"])
        assert lin_opened2["first_open"] is False
        assert lin_opened2["final_wish"] == lin_opened["final_wish"]
        assert "outcome" not in lin_opened2 and not any(k.startswith("revisit") for k in lin_opened2)

        # Xiaolin deletes own private content -> Xiaolin's wish is wiped, Aning's note & wish remain intact!
        assert complete_test_erasure(pg, clock, xiaolin["id"], exp_id)["own_seals"] == 1
        with pytest.raises(HTTPException):
            open_my_wish(pg, cipher, clock, user_id=xiaolin["id"], sealed_wish_id=lin_seal["sealed_wish_id"])
        aning_still_ok = open_experience_items(pg, cipher, clock, user_id=aning["id"], experience_id=exp_id)
        assert read_received(aning["id"], aning_still_ok) == "等你第一次登台，我坐第一排"
        assert open_my_wish(pg, cipher, clock, user_id=aning["id"],
                            sealed_wish_id=aning_seal["sealed_wish_id"])["final_wish"] == "完成人生第一次个人演出"


def test_concurrent_claim_binds_one_friend_and_replay_is_idempotent():
    start = datetime(2026, 12, 24, 21, 0, 0, tzinfo=BJ_TZ)
    with _setup(start) as (pg, pay_gw, cfg, cipher, clock):
        with pg.transaction("api") as conn:
            buyer = resolve_or_create_user(conn, cfg, openid="wx_b", now=clock.now_utc())
            u1 = resolve_or_create_user(conn, cfg, openid="wx_u1", now=clock.now_utc())
            u2 = resolve_or_create_user(conn, cfg, openid="wx_u2", now=clock.now_utc())

        paid = _buy_paid(pg, pay_gw, cfg, clock, buyer)
        invite = invite_test_friend(pg, cfg, clock, buyer["id"], paid["experience_id"])
        barrier = threading.Barrier(2)
        outcomes: list[str] = ["", ""]

        def racer(idx: int, uid: int) -> None:
            barrier.wait()
            try:
                confirm_claim_invite(pg, cipher, clock, token=invite["token"], claimer_user_id=uid)
                outcomes[idx] = "OK"
            except HTTPException:
                outcomes[idx] = "FAIL"

        t1 = threading.Thread(target=racer, args=(0, u1["id"]))
        t2 = threading.Thread(target=racer, args=(1, u2["id"]))
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        assert sorted(outcomes) == ["FAIL", "OK"]

        winner_id = u1["id"] if outcomes[0] == "OK" else u2["id"]
        result = confirm_claim_invite(pg, cipher, clock, token=invite["token"], claimer_user_id=winner_id)
        assert result["idempotent"] and result["seat_id"] == invite["seat_id"]
        assert list_my_wishes(pg, clock, user_id=winner_id)["items"][0]["received_notes_count"] == 0


def test_unfinished_pair_expires_before_unclaimed_invitation():
    start = datetime(2026, 12, 24, 20, tzinfo=BJ_TZ)
    with _setup(start) as (pg, gateway, cfg, cipher, clock):
        with pg.transaction() as conn:
            buyer, friend, other = [resolve_or_create_user(conn, cfg, openid=name, now=clock.now_utc())
                                    for name in ("buyer", "friend", "other")]
        eid = _buy_paid(pg, gateway, cfg, clock, buyer, seat_count=3)["experience_id"]
        active, unused = [invite_test_friend(pg, cfg, clock, buyer["id"], eid, index=i) for i in (0, 1)]
        seal_test_buyer(pg, cfg, clock, buyer["id"], eid)
        confirm_claim_invite(pg, cipher, clock, token=active["token"], claimer_user_id=friend["id"])
        clock.advance(days=7, minutes=-1)
        sid = active["seat_id"]
        version = guide_test_wish(pg, cfg, clock, friend["id"], sid)
        reply = save_reply(pg, cipher, clock, user_id=friend["id"], seat_id=sid, invite_id=active["invite_id"],
                           expected_draft_version=version, expected_reply_version=0, body="未封存的回信", signature="朋友")
        assert cleanup_expired_experience(pg, clock, experience_id=eid, seat_id=sid)["retry_at"] > clock.now_utc()
        clock.advance(minutes=1)
        with pytest.raises(HTTPException):
            confirm_seal_wish(pg, cipher, clock, user_id=friend["id"], seat_id=sid,
                              confirmed_explicitly=True, expected_draft_version=version,
                              expected_reply_version=reply["reply_version"], expected_invite_id=active["invite_id"])
        assert cleanup_expired_experience(pg, clock, experience_id=eid, seat_id=sid) == {
            "purged_drafts": 1, "expired_invites": 0, "voided_notes": 1}
        assert preview_self_write_invite(pg, clock, token=unused["token"], viewer_user_id=other["id"])["status"] == "CLAIMABLE"
        clock.advance(days=23)
        with pytest.raises(HTTPException) as late:
            confirm_claim_invite(pg, cipher, clock, token=unused["token"], claimer_user_id=other["id"])
        assert late.value.status_code == 410
        assert cleanup_expired_experience(pg, clock, experience_id=eid) == {
            "purged_drafts": 0, "expired_invites": 1, "voided_notes": 1}
        with pg.transaction() as conn:
            assert conn.execute("SELECT current_wish_encrypted, reply_encrypted FROM wish_drafts WHERE seat_id=%s",
                                (sid,)).fetchone() == {"current_wish_encrypted": "", "reply_encrypted": ""}
            assert not conn.execute("SELECT id FROM ai_turns WHERE seat_id=%s", (sid,)).fetchall()
        clock.set(datetime(2027, 12, 24, tzinfo=BJ_TZ))
        assert not open_experience_items(pg, cipher, clock, user_id=buyer["id"], experience_id=eid)["received_notes"]
        with pytest.raises(HTTPException) as unavailable:
            open_experience_items(pg, cipher, clock, user_id=other["id"], experience_id=eid)
        assert unavailable.value.status_code == 404


def test_joint_letter_keeps_return_right_after_erasing_own_wish():
    start = datetime(2026, 12, 24, 20, tzinfo=BJ_TZ)
    with _setup(start) as (pg, gateway, cfg, cipher, clock):
        with pg.transaction() as conn:
            buyer, friend, other = [resolve_or_create_user(conn, cfg, openid=name, now=clock.now_utc())
                                    for name in ("buyer", "friend", "other")]
        eid = _buy_paid(pg, gateway, cfg, clock, buyer)["experience_id"]
        invite = invite_test_friend(pg, cfg, clock, buyer["id"], eid)
        confirm_claim_invite(pg, cipher, clock, token=invite["token"], claimer_user_id=friend["id"])
        seal_test_buyer(pg, cfg, clock, buyer["id"], eid)
        seal_test_friend(pg, cfg, clock, friend["id"], invite)
        complete_test_erasure(pg, clock, buyer["id"], eid)
        clock.advance(days=31)
        for person in (buyer, friend):
            item = list_my_wishes(pg, clock, user_id=person["id"])["items"][0]
            assert (item["sealed_wish_id"] is None) == (person == buyer)
            assert item["can_save_return_card"] and item["received_notes_count"] == 1
        with pg.transaction() as conn:
            assert not can_save_return_card(conn, eid, other["id"])


@pytest.mark.parametrize("opened_before", [False, True])
def test_old_question_and_followup_remain_stored_but_are_never_offered(opened_before):
    with _setup(datetime(2026, 12, 24, 21, tzinfo=BJ_TZ)) as (pg, gw, cfg, cipher, clock):
        with pg.transaction() as conn:
            owner = resolve_or_create_user(conn, cfg, openid="prior-edition", now=clock.now_utc())
        uid = owner["id"]
        exp = _buy_paid(pg, gw, cfg, clock, owner)["experience_id"]
        wid = seal_test_buyer(pg, cfg, clock, uid, exp)["sealed_wish_id"]
        clock.set(datetime(2027, 12, 24, 0, 1, tzinfo=BJ_TZ))
        now = clock.now_utc()
        with pg.transaction() as conn:
            sw = conn.execute("SELECT * FROM sealed_wishes WHERE id=%s AND owner_user_id=%s", (wid, uid)).fetchone()
            assert sw["revisit_question_encrypted"] == sw["revisit_old_answer_encrypted"] == ""
            prefix = f"sealed_wishes:{sw['seat_id']}:{uid}:"
            original = cipher.decrypt_text(sw["final_wish_encrypted"], aad=prefix+"final_wish")
            # A historical receipt can contain both a question and a later journal.
            question = cipher.encrypt_text("旧问题", aad=prefix+"revisit_q")
            answer = cipher.encrypt_text("旧回答", aad=prefix+"revisit_a")
            conn.execute("""UPDATE sealed_wishes SET revisit_question_encrypted=%s,revisit_old_answer_encrypted=%s
                         WHERE id=%s AND owner_user_id=%s""", (question, answer, wid, uid))
            if opened_before:
                later = cipher.encrypt_text("后来的回答", aad=f"wish_openings:{wid}:{uid}:new_answer")
                reflection = cipher.encrypt_text("历史感想", aad=f"wish_outcomes:{wid}:{uid}:reflection")
                conn.execute("""INSERT INTO wish_openings
                    (sealed_wish_id,owner_user_id,revisit_status,revisit_new_answer_encrypted,opened_at,updated_at)
                    VALUES (%s,%s,'ANSWERED',%s,%s,%s)""", (wid, uid, later, now, now))
                conn.execute("""INSERT INTO wish_outcomes
                    (sealed_wish_id,owner_user_id,outcome_status,reflection_encrypted,recorded_at,updated_at)
                    VALUES (%s,%s,'PARTIAL',%s,%s,%s)""", (wid, uid, reflection, now, now))
        for first in (not opened_before, False):
            result = open_my_wish(pg, cipher, clock, user_id=uid, sealed_wish_id=wid)
            assert result["first_open"] is first and result["stage"] == "OPENED"
            assert result["final_wish"] == original
            assert not any(k.startswith(("outcome", "revisit")) for k in result)
        with pg.transaction() as conn:
            row = conn.execute("SELECT * FROM sealed_wishes WHERE id=%s", (wid,)).fetchone()
            assert row["revisit_question_encrypted"] == question and row["revisit_old_answer_encrypted"] == answer
            receipt = conn.execute("SELECT * FROM wish_openings WHERE sealed_wish_id=%s", (wid,)).fetchone()
            journal = conn.execute("SELECT * FROM wish_outcomes WHERE sealed_wish_id=%s", (wid,)).fetchone()
            if opened_before:
                assert receipt["revisit_status"] == "ANSWERED" and receipt["revisit_new_answer_encrypted"] == later
                assert journal["reflection_encrypted"] == reflection
            else:
                assert receipt["revisit_status"] == "NO_QUESTION" and not journal
