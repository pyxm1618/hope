from __future__ import annotations

import os
import threading
from datetime import datetime
from typing import Any

from contextlib import contextmanager

import pytest
from fastapi import HTTPException

from app.hope.auth import resolve_or_create_user
from app.hope.clock import BJ_TZ, Clock
from app.hope.experiences import (
    apply_for_gift_claim,
    cleanup_expired_experience,
    confirm_claim_invite,
    confirm_gift_claim,
    confirm_seal_wish,
    create_self_write_invite,
    delete_own_private_content,
    get_or_init_draft,
    list_live_shared_sentences_for_target,
    list_my_wishes,
    list_sent_seats,
    open_experience_items,
    open_my_wish,
    preview_blessing_card,
    preview_gift_card,
    preview_self_write_invite,
    record_wish_outcome,
    reissue_gift_card,
    respond_to_shared_sentence,
    revoke_self_write_invite,
    save_wish_draft,
    seal_gifted_wish,
    send_sealed_note,
    share_sentence_with_companion,
    submit_free_blessing,
)
from app.hope.orders import confirm_payment_from_wx_payload, create_order
from app.hope.pg import PgDatabase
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


def _buy_experience(pg, pay_gw, cfg, clock, buyer: dict[str, Any], seat_count: int = 2, unlock: str = "2027-12-24", intent: str = "ci_1") -> dict[str, Any]:
    o = create_order(
        pg, pay_gw, cfg, clock,
        buyer_user_id=buyer["id"], buyer_openid=buyer["openid"],
        seat_count=seat_count, unlock_date_str=unlock, checkout_intent=intent,
        agreed_after_sales=True, entry_source="ORGANIC",
    )
    paid = confirm_payment_from_wx_payload(
        pg, cfg, clock,
        resource={
            "appid": cfg.wx_appid,
            "mchid": cfg.wxpay_mchid,
            "out_trade_no": o["out_trade_no"],
            "transaction_id": f"TX_{o['out_trade_no']}",
            "trade_state": "SUCCESS",
            "payer": {"openid": buyer["openid"]},
            "amount": {"total": o["amount_fen"], "payer_total": o["amount_fen"], "currency": "CNY"},
            "success_time": clock.now_bj().replace(microsecond=0).isoformat(),
        },
    )
    assert paid["pay_status"] == "PAID"
    return paid


def test_async_two_person_journey_and_isolation():
    """PRD flagship scenario: Xiaolin & Aning asynchronous write, seal, notes, free blessings, and next-year unlock."""
    start = datetime(2026, 12, 24, 21, 30, 0, tzinfo=BJ_TZ)
    with _setup(start) as (pg, pay_gw, cfg, cipher, clock):
        with pg.transaction("api") as conn:
            xiaolin = resolve_or_create_user(conn, cfg, openid="wx_xiaolin", now=clock.now_utc())
            aning = resolve_or_create_user(conn, cfg, openid="wx_aning", now=clock.now_utc())
            friend = resolve_or_create_user(conn, cfg, openid="wx_friend", now=clock.now_utc())
            stranger = resolve_or_create_user(conn, cfg, openid="wx_stranger", now=clock.now_utc())

        paid = _buy_experience(pg, pay_gw, cfg, clock, xiaolin, seat_count=2, unlock="2027-12-24")
        exp_id = paid["experience_id"]

        # Xiaolin checks sent seats -> 1 companion seat, unused
        sent = list_sent_seats(pg, clock, buyer_user_id=xiaolin["id"], experience_id=exp_id)
        assert len(sent["seats"]) == 1
        assert sent["seats"][0]["usage_status"] == "未使用"
        comp_seat_id = sent["seats"][0]["seat_id"]

        # Xiaolin creates invite with attached sealed note
        inv = create_self_write_invite(
            pg, cipher, clock,
            buyer_user_id=xiaolin["id"], seat_id=comp_seat_id,
            sender_display_name="小林", recipient_label="阿宁",
            buyer_private_memo="备注仅自己看",
            attached_note_body="等你第一次登台，我坐第一排",
        )
        assert inv["has_attached_note"] is True

        # Xiaolin writes & seals own wish tonight (handwritten)
        my_lin = list_my_wishes(pg, clock, user_id=xiaolin["id"])
        lin_seat_id = my_lin["items"][0]["my_seat_id"]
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

        # Friend leaves a free blessing on Xiaolin's blessing card
        b_prev = preview_blessing_card(pg, clock, blessing_card_token=lin_seal["blessing_card_token"])
        assert b_prev["status"] == "OPEN"
        submit_free_blessing(
            pg, cipher, clock,
            blessing_card_token=lin_seal["blessing_card_token"],
            author_user_id=friend["id"], author_display_name="老王",
            body="祝你和阿姨玩得开心！", confirmed_recipient=True,
        )
        # Before unlock, Xiaolin only sees blessing count=1, never body
        lin_check = list_my_wishes(pg, clock, user_id=xiaolin["id"])
        assert lin_check["items"][0]["blessing_count"] == 1

        # Next day noon: Aning previews invite (does NOT claim yet) then confirms claim!
        clock.set(datetime(2026, 12, 25, 12, 0, 0, tzinfo=BJ_TZ))
        prev = preview_self_write_invite(pg, clock, token=inv["token"], viewer_user_id=aning["id"])
        assert prev["status"] == "CLAIMABLE"
        assert "第一排" not in str(prev)  # Preview NEVER leaks note body!

        # Confirm claim binds seat + attached note!
        claimed = confirm_claim_invite(pg, cipher, clock, token=inv["token"], claimer_user_id=aning["id"], claimer_display_name="阿宁")
        assert claimed["attached_note_bound"] is True

        # Buyer now sees "已使用", STILL cannot see Aning's progress, seal status, or phone (exact field whitelist!)
        sent2 = list_sent_seats(pg, clock, buyer_user_id=xiaolin["id"], experience_id=exp_id)
        seat_view = sent2["seats"][0]
        assert seat_view["usage_status"] == "已使用"
        assert set(seat_view.keys()) == {
            "seat_id", "seat_index", "display_label", "buyer_private_memo",
            "mode", "usage_status", "is_used", "write_window_ended",
            "unlock_date", "active_invite_token", "gift", "invite_has_note", "sent_own_note",
        }

        assert seat_view["sent_own_note"] is True
        assert seat_view["invite_has_note"] is False  # no active invitation after binding
        # Aning sends a mutual sealed note back to Xiaolin (even though Xiaolin already sealed!)
        send_sealed_note(
            pg, cipher, clock,
            experience_id=exp_id, sender_user_id=aning["id"], recipient_user_id=xiaolin["id"],
            sender_display_name="阿宁", body="谢谢你一直鼓励我！",
        )
        # Aning seals own wish
        save_wish_draft(pg, cipher, clock, user_id=aning["id"], seat_id=claimed["seat_id"], wish_text="完成人生第一次个人演出")
        aning_seal = confirm_seal_wish(pg, cipher, clock, user_id=aning["id"], seat_id=claimed["seat_id"], confirmed_explicitly=True, expected_draft_version=observed_draft_version(pg, claimed["seat_id"]))

        # Jump to 2027-12-23 23:59:59 BJ -> still locked!
        clock.set(datetime(2027, 12, 23, 23, 59, 59, tzinfo=BJ_TZ))
        with pytest.raises(HTTPException):
            open_my_wish(pg, cipher, clock, user_id=aning["id"], sealed_wish_id=aning_seal["sealed_wish_id"])

        # Jump to 2027-12-24 00:00:00 BJ -> UNLOCKED!
        clock.set(datetime(2027, 12, 24, 0, 0, 0, tzinfo=BJ_TZ))

        # Free blessings stop strictly at 00:00 on unlock_date!
        with pytest.raises(HTTPException) as e_bls:
            submit_free_blessing(
                pg, cipher, clock,
                blessing_card_token=lin_seal["blessing_card_token"],
                author_user_id=friend["id"], author_display_name="老王",
                body="迟到的祝福", confirmed_recipient=True,
            )
        assert e_bls.value.status_code == 403

        # Aning opens independently (no fabricated revisit question since handwritten!)
        aning_opened = open_my_wish(pg, cipher, clock, user_id=aning["id"], sealed_wish_id=aning_seal["sealed_wish_id"])
        assert aning_opened["stage"] == "OPENED"
        assert aning_opened["first_open"] is True
        repeat = open_my_wish(pg, cipher, clock, user_id=aning["id"], sealed_wish_id=aning_seal["sealed_wish_id"])
        assert repeat["first_open"] is False and repeat["final_wish"] == aning_opened["final_wish"]
        assert aning_opened["revisit_status"] == "NO_QUESTION"
        assert aning_opened["final_wish"] == "完成人生第一次个人演出"

        aning_items = open_experience_items(pg, cipher, clock, user_id=aning["id"], experience_id=exp_id)
        assert len(aning_items["received_notes"]) == 1
        assert aning_items["received_notes"][0]["body"] == "等你第一次登台，我坐第一排"

        # Xiaolin opens own wish, sees Aning's note & friend's blessing, CANNOT read Aning's wish!
        lin_opened = open_my_wish(pg, cipher, clock, user_id=xiaolin["id"], sealed_wish_id=lin_seal["sealed_wish_id"])
        assert lin_opened["final_wish"] == "明年和妈妈去看一次海"
        lin_items = open_experience_items(pg, cipher, clock, user_id=xiaolin["id"], experience_id=exp_id)
        assert lin_items["received_notes"][0]["body"] == "谢谢你一直鼓励我！"
        assert lin_items["free_blessings"][0]["body"] == "祝你和阿姨玩得开心！"
        with pytest.raises(HTTPException) as e_cross:
            open_my_wish(pg, cipher, clock, user_id=xiaolin["id"], sealed_wish_id=aning_seal["sealed_wish_id"])
        assert e_cross.value.status_code == 404

        # Stranger scanning ticket sees ZERO items!
        assert list_my_wishes(pg, clock, user_id=stranger["id"])["items"] == []

        # Private outcome visible only to owner
        record_wish_outcome(
            pg, cipher, clock,
            user_id=xiaolin["id"], sealed_wish_id=lin_seal["sealed_wish_id"],
            outcome_status="ACHIEVED", reflection="去了青岛，妈妈很开心",
        )
        lin_opened2 = open_my_wish(pg, cipher, clock, user_id=xiaolin["id"], sealed_wish_id=lin_seal["sealed_wish_id"])
        assert lin_opened2["first_open"] is False
        assert lin_opened2["outcome"]["outcome_status"] == "ACHIEVED"
        assert lin_opened2["outcome"]["reflection"] == "去了青岛，妈妈很开心"

        # Xiaolin deletes own private content -> Xiaolin's wish is wiped, Aning's note & wish remain intact!
        del_res = delete_own_private_content(pg, clock, user_id=xiaolin["id"], impact_acknowledged=True)
        assert del_res["deleted_sealed_wishes"] == 1
        with pytest.raises(HTTPException):
            open_my_wish(pg, cipher, clock, user_id=xiaolin["id"], sealed_wish_id=lin_seal["sealed_wish_id"])
        aning_still_ok = open_experience_items(pg, cipher, clock, user_id=aning["id"], experience_id=exp_id)
        assert aning_still_ok["received_notes"][0]["body"] == "等你第一次登台，我坐第一排"


def test_concurrent_claim_race_and_revoke_voids_note():
    start = datetime(2026, 12, 24, 21, 0, 0, tzinfo=BJ_TZ)
    with _setup(start) as (pg, pay_gw, cfg, cipher, clock):
        with pg.transaction("api") as conn:
            buyer = resolve_or_create_user(conn, cfg, openid="wx_b", now=clock.now_utc())
            u1 = resolve_or_create_user(conn, cfg, openid="wx_u1", now=clock.now_utc())
            u2 = resolve_or_create_user(conn, cfg, openid="wx_u2", now=clock.now_utc())

        paid = _buy_experience(pg, pay_gw, cfg, clock, buyer, seat_count=2)
        seat_id = list_sent_seats(pg, clock, buyer_user_id=buyer["id"], experience_id=paid["experience_id"])["seats"][0]["seat_id"]

        inv1 = create_self_write_invite(
            pg, cipher, clock, buyer_user_id=buyer["id"], seat_id=seat_id,
            sender_display_name="买主", attached_note_body="旧便笺应该作废",
        )
        # Revoke voids old card & old note
        revoke_self_write_invite(pg, clock, buyer_user_id=buyer["id"], seat_id=seat_id)
        with pytest.raises(HTTPException):
            confirm_claim_invite(pg, cipher, clock, token=inv1["token"], claimer_user_id=u1["id"])

        # Re-issue WITHOUT note and race 2 concurrent claimers -> strictly 1 wins!
        inv2 = create_self_write_invite(
            pg, cipher, clock, buyer_user_id=buyer["id"], seat_id=seat_id,
            sender_display_name="买主", attached_note_body="",
        )
        barrier = threading.Barrier(2)
        outcomes: list[str] = ["", ""]

        def racer(idx: int, uid: int) -> None:
            barrier.wait()
            try:
                confirm_claim_invite(pg, cipher, clock, token=inv2["token"], claimer_user_id=uid)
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

        # Winner does NOT inherit old voided note!
        winner_id = u1["id"] if outcomes[0] == "OK" else u2["id"]
        clock.set(datetime(2027, 12, 24, 0, 0, 0, tzinfo=BJ_TZ))
        items = open_experience_items(pg, cipher, clock, user_id=winner_id, experience_id=paid["experience_id"])
        assert items["received_notes"] == []


def test_gifted_wish_delayed_delivery_and_short_code_binding():
    start = datetime(2026, 12, 24, 21, 0, 0, tzinfo=BJ_TZ)
    with _setup(start) as (pg, pay_gw, cfg, cipher, clock):
        with pg.transaction("api") as conn:
            buyer = resolve_or_create_user(conn, cfg, openid="wx_gb", now=clock.now_utc())
            recipient = resolve_or_create_user(conn, cfg, openid="wx_gr", now=clock.now_utc())
            eavesdropper = resolve_or_create_user(conn, cfg, openid="wx_ge", now=clock.now_utc())

        paid = _buy_experience(pg, pay_gw, cfg, clock, buyer, seat_count=2, unlock="2027-12-24")
        exp_id = paid["experience_id"]
        seat_id = list_sent_seats(pg, clock, buyer_user_id=buyer["id"], experience_id=exp_id)["seats"][0]["seat_id"]

        gift = seal_gifted_wish(
            pg, cipher, clock,
            buyer_user_id=buyer["id"], seat_id=seat_id,
            author_display_name="哥哥", recipient_label="妹妹", buyer_private_memo="明年惊喜",
            body="我希望你考上理想的大学！",
        )

        # Jump 1 full year later to unlock date! (Well past 24h write window AND original 7-day card expiry!)
        clock.set(datetime(2027, 12, 24, 10, 0, 0, tzinfo=BJ_TZ))
        # Cleanup runs after 24h but MUST preserve sealed gift!
        cleanup_expired_experience(pg, clock, experience_id=exp_id)

        # Original card expired -> buyer reissues fresh card on unlock day
        assert preview_gift_card(pg, clock, card_token=gift["card_token"], viewer_user_id=recipient["id"])["status"] == "EXPIRED"
        reissued = reissue_gift_card(pg, clock, buyer_user_id=buyer["id"], gift_id=gift["gift_id"])

        # Eavesdropper holding link CANNOT read gift body before sender confirms!
        prev_e = preview_gift_card(pg, clock, card_token=reissued["card_token"], viewer_user_id=eavesdropper["id"])
        assert "大学" not in str(prev_e)
        with pytest.raises(HTTPException) as unavailable:
            open_experience_items(pg, cipher, clock, user_id=eavesdropper["id"], experience_id=exp_id)
        assert unavailable.value.status_code == 404

        # Recipient applies -> gets 6-digit code -> wrong code rejected -> right code binds!
        claim = apply_for_gift_claim(pg, clock, card_token=reissued["card_token"], applicant_user_id=recipient["id"], applicant_display_name="妹妹")
        with pytest.raises(HTTPException):
            confirm_gift_claim(pg, clock, buyer_user_id=buyer["id"], claim_request_id=claim["claim_request_id"], verify_code="000000")

        bound = confirm_gift_claim(pg, clock, buyer_user_id=buyer["id"], claim_request_id=claim["claim_request_id"], verify_code=claim["verify_code"])
        assert bound["can_open_immediately"] is True

        # Now both recipient AND buyer can read gift; eavesdropper still cannot!
        r_items = open_experience_items(pg, cipher, clock, user_id=recipient["id"], experience_id=exp_id)
        assert len(r_items["gifts"]) == 1 and r_items["gifts"][0]["body"] == "我希望你考上理想的大学！"
        with pytest.raises(HTTPException) as unavailable:
            open_experience_items(pg, cipher, clock, user_id=eavesdropper["id"], experience_id=exp_id)
        assert unavailable.value.status_code == 404


def test_voluntary_share_invalidation_and_expiry_matrix():
    """Tests PRD §2: share sentence -> respond -> edit invalidates -> unsealed expiry invalidates share but preserves notes."""
    start = datetime(2026, 12, 24, 21, 0, 0, tzinfo=BJ_TZ)
    with _setup(start) as (pg, pay_gw, cfg, cipher, clock):
        with pg.transaction("api") as conn:
            u_a = resolve_or_create_user(conn, cfg, openid="wx_sa", now=clock.now_utc())
            u_b = resolve_or_create_user(conn, cfg, openid="wx_sb", now=clock.now_utc())
            u_c = resolve_or_create_user(conn, cfg, openid="wx_sc", now=clock.now_utc())

        paid = _buy_experience(pg, pay_gw, cfg, clock, u_a, seat_count=3, unlock="2027-12-24")
        exp_id = paid["experience_id"]
        sent = list_sent_seats(pg, clock, buyer_user_id=u_a["id"], experience_id=exp_id)["seats"]

        # Seat 2 claimed by B (with note from A); Seat 3 invited with note but NEVER claimed!
        inv_b = create_self_write_invite(pg, cipher, clock, buyer_user_id=u_a["id"], seat_id=sent[0]["seat_id"], sender_display_name="A", attached_note_body="A给B的便笺")
        claim_b = confirm_claim_invite(pg, cipher, clock, token=inv_b["token"], claimer_user_id=u_b["id"], claimer_display_name="B")
        create_self_write_invite(pg, cipher, clock, buyer_user_id=u_a["id"], seat_id=sent[1]["seat_id"], sender_display_name="A", attached_note_body="无人领取的便笺")

        seat_a_id = list_my_wishes(pg, clock, user_id=u_a["id"])["items"][0]["my_seat_id"]

        # A drafts v1 & shares with B; B responds
        save_wish_draft(pg, cipher, clock, user_id=u_a["id"], seat_id=seat_a_id, wish_text="第一版愿望")
        sh1 = share_sentence_with_companion(pg, cipher, clock, author_user_id=u_a["id"], seat_id=seat_a_id, target_user_id=u_b["id"], expected_draft_version=observed_draft_version(pg, seat_a_id))
        live_b = list_live_shared_sentences_for_target(pg, cipher, clock, viewer_user_id=u_b["id"], experience_id=exp_id)
        assert len(live_b) == 1 and live_b[0]["sentence"] == "第一版愿望"
        respond_to_shared_sentence(pg, cipher, clock, responder_user_id=u_b["id"], shared_sentence_id=sh1["shared_sentence_id"], body="加油v1")

        assert list_live_shared_sentences_for_target(pg,cipher,clock,viewer_user_id=u_c["id"],experience_id=exp_id)==[]
        assert list_live_shared_sentences_for_target(pg,cipher,clock,viewer_user_id=u_c["id"],experience_id=987654321)==[]
        for i in range(49):
            respond_to_shared_sentence(pg,cipher,clock,responder_user_id=u_b["id"],shared_sentence_id=sh1["shared_sentence_id"],body=f"测试回应 {i+2}")
        with pytest.raises(HTTPException) as capped:
            respond_to_shared_sentence(pg,cipher,clock,responder_user_id=u_b["id"],shared_sentence_id=sh1["shared_sentence_id"],body="第51份")
        assert capped.value.status_code==429
        limited=list_live_shared_sentences_for_target(pg,cipher,clock,viewer_user_id=u_b["id"],experience_id=exp_id)[0]
        assert len(limited["responses"])==limited["response_limit"]==50 and not limited["additional_history"]
        assert limited["responses"][-1]["body"]=="测试回应 50"
        # Represent an old pre-limit row using a copy of one legitimate synthetic receipt.
        with pg.transaction() as conn:
            conn.execute("""INSERT INTO shared_responses(shared_sentence_id,experience_id,author_user_id,responder_user_id,
                body_encrypted,status,created_at,updated_at) SELECT shared_sentence_id,experience_id,author_user_id,responder_user_id,
                body_encrypted,status,created_at,updated_at FROM shared_responses WHERE shared_sentence_id=%s ORDER BY id LIMIT 1""",(sh1["shared_sentence_id"],))
        limited=list_live_shared_sentences_for_target(pg,cipher,clock,viewer_user_id=u_b["id"],experience_id=exp_id)[0]
        assert len(limited["responses"])==50 and limited["additional_history"] is True

        # A edits draft to v2 -> invalidates old share & response! New draft defaults private!
        upd = save_wish_draft(pg, cipher, clock, user_id=u_a["id"], seat_id=seat_a_id, wish_text="第二版愿望")
        assert upd["shares_invalidated"] is True
        assert list_live_shared_sentences_for_target(pg, cipher, clock, viewer_user_id=u_b["id"], experience_id=exp_id) == []

        # A shares v2 with B, B responds, A seals v2!
        sh2 = share_sentence_with_companion(pg, cipher, clock, author_user_id=u_a["id"], seat_id=seat_a_id, target_user_id=u_b["id"], expected_draft_version=observed_draft_version(pg, seat_a_id))
        respond_to_shared_sentence(pg, cipher, clock, responder_user_id=u_b["id"], shared_sentence_id=sh2["shared_sentence_id"], body="支持v2")
        confirm_seal_wish(pg, cipher, clock, user_id=u_a["id"], seat_id=seat_a_id, confirmed_explicitly=True, expected_draft_version=observed_draft_version(pg, seat_a_id))

        # Preserve arbitrary pre-limit history, including ties in creation time.
        from app.hope.experiences import open_response_page
        sid=sh2["shared_sentence_id"]
        with pg.transaction() as conn:
            conn.execute("""INSERT INTO shared_responses(shared_sentence_id,experience_id,author_user_id,responder_user_id,
                body_encrypted,status,created_at,updated_at) SELECT shared_sentence_id,experience_id,author_user_id,
                responder_user_id,body_encrypted,status,created_at,updated_at FROM shared_responses,generate_series(1,101)
                WHERE shared_sentence_id=%s""",(sid,))
        with pytest.raises(HTTPException) as not_yet:
            open_response_page(pg,cipher,clock,user_id=u_b["id"],experience_id=exp_id,sentence_id=sid,after=1)
        assert not_yet.value.status_code==403

        # Immediately after A seals, live preview stops!
        assert list_live_shared_sentences_for_target(pg, cipher, clock, viewer_user_id=u_b["id"], experience_id=exp_id) == []

        # B shares draft with A, A responds, BUT B NEVER SEALS before 24h deadline!
        save_wish_draft(pg, cipher, clock, user_id=u_b["id"], seat_id=claim_b["seat_id"], wish_text="B未封存的草稿")
        sh_b = share_sentence_with_companion(pg, cipher, clock, author_user_id=u_b["id"], seat_id=claim_b["seat_id"], target_user_id=u_a["id"], expected_draft_version=observed_draft_version(pg, claim_b["seat_id"]))
        respond_to_shared_sentence(pg, cipher, clock, responder_user_id=u_a["id"], shared_sentence_id=sh_b["shared_sentence_id"], body="A对B草稿的回应")

        # Expire 24h write window & run cleanup
        clock.advance(hours=25)
        cleaned = cleanup_expired_experience(pg, clock, experience_id=exp_id)
        assert cleaned["purged_drafts"] == 1
        assert cleaned["expired_invites"] == 1
        assert cleaned["voided_notes"] == 1
        assert cleaned["invalidated_shares"] == 1

        # Jump to unlock date:
        clock.set(datetime(2027, 12, 24, 0, 0, 0, tzinfo=BJ_TZ))
        # B never sealed own wish, yet B STILL receives A's independent note AND A's sealed shared v2 + B's response!
        b_open = open_experience_items(pg, cipher, clock, user_id=u_b["id"], experience_id=exp_id)
        assert len(b_open["received_notes"]) == 1 and b_open["received_notes"][0]["body"] == "A给B的便笺"
        assert len(b_open["shared_sentences"]) == 1
        first=b_open["shared_sentences"][0]
        ids=[r["response_id"] for r in first["responses"]]
        assert len(ids)==50
        cursor=first["next_response_after"]
        for expected in (50,2):
            part=open_response_page(pg,cipher,clock,user_id=u_b["id"],experience_id=exp_id,sentence_id=sid,after=cursor)
            assert len(part["responses"])==expected
            ids.extend(r["response_id"] for r in part["responses"])
            cursor=part["next_response_after"]
        assert cursor is None and ids==sorted(set(ids)) and len(ids)==102
        for wrong_user,wrong_exp,wrong_sentence,wrong_after in [
            (u_c["id"],exp_id,sid,ids[0]),(u_b["id"],exp_id,sid,9999999),
            (u_b["id"],exp_id,sh1["shared_sentence_id"],ids[0])]:
            with pytest.raises(HTTPException):
                open_response_page(pg,cipher,clock,user_id=wrong_user,experience_id=wrong_exp,
                                  sentence_id=wrong_sentence,after=wrong_after)
        assert b_open["shared_sentences"][0]["sentence"] == "第二版愿望"
        assert b_open["shared_sentences"][0]["responses"][0]["body"] == "支持v2"

        # A CANNOT see B's unsealed draft or response; A sees "未领取，便笺未送达" for seat 3's unclaimed note!
        a_open = open_experience_items(pg, cipher, clock, user_id=u_a["id"], experience_id=exp_id)
        assert all(s["sentence"] != "B未封存的草稿" for s in a_open["shared_sentences"])
        assert any(sn["status_label"] == "未领取，便笺未送达" for sn in a_open["sent_notes_status"])
        with pytest.raises(HTTPException) as unavailable:
            open_experience_items(pg, cipher, clock, user_id=u_c["id"], experience_id=exp_id)
        assert unavailable.value.status_code == 404


def test_locked_share_author_keeps_return_right_after_soft_deleting_own_wish():
    from app.hope.experiences import can_save_return_card, delete_own_private_content

    start = datetime(2026, 12, 24, 20, 0, tzinfo=BJ_TZ)
    with _setup(start) as (pg,pay_gw,cfg,cipher,clock):
        with pg.transaction("api") as conn:
            a,b,c=[resolve_or_create_user(conn,cfg,openid=key,now=clock.now_utc())
                   for key in ("share_return_a","share_return_b","share_return_outside")]
        exp_id=_buy_experience(pg,pay_gw,cfg,clock,a,seat_count=2,unlock="2027-12-24")["experience_id"]
        second=list_sent_seats(pg,clock,buyer_user_id=a["id"],experience_id=exp_id)["seats"][0]["seat_id"]
        inv=create_self_write_invite(pg,cipher,clock,buyer_user_id=a["id"],seat_id=second,sender_display_name="A")
        confirm_claim_invite(pg,cipher,clock,token=inv["token"],claimer_user_id=b["id"],claimer_display_name="B")
        seat=list_my_wishes(pg,clock,user_id=a["id"])["items"][0]["my_seat_id"]
        draft=save_wish_draft(pg,cipher,clock,user_id=a["id"],seat_id=seat,wish_text="锁定双方共同约定")
        share_sentence_with_companion(pg,cipher,clock,author_user_id=a["id"],seat_id=seat,target_user_id=b["id"],
                                      expected_draft_version=draft["draft_version"])
        confirm_seal_wish(pg,cipher,clock,user_id=a["id"],seat_id=seat,confirmed_explicitly=True,
                          expected_draft_version=draft["draft_version"])
        delete_own_private_content(pg,clock,user_id=a["id"],impact_acknowledged=True)
        for person in (a,b):
            item=list_my_wishes(pg,clock,user_id=person["id"])["items"][0]
            assert item["sealed_wish_id"] is None and item["can_save_return_card"] is True
            assert item["received_notes_count"] == 0
        with pg.transaction("api") as conn:
            assert not can_save_return_card(conn,exp_id,c["id"])
