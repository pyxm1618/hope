from datetime import datetime, timedelta
from tests.test_hope_m2_commerce import _env, _wx_paid_payload
from app.hope.auth import resolve_or_create_user
from app.hope.clock import BJ_TZ
from app.hope.ai_guide import AIGuideService, MockAIGuideProvider
from app.hope.sms import SmsReminderService, MockSmsProvider
from app.hope import experiences as ex
from app.hope.orders import create_order, confirm_payment_from_wx_payload
from fastapi import HTTPException
from tests.pg_test_helper import observed_draft_version


def denied(label, action):
    try:
        action()
    except HTTPException as e:
        assert e.status_code in (400, 403, 404, 409, 410, 422), e.status_code
    else:
        raise AssertionError("NOT BLOCKED: " + label)


def test_joint_letters_eligibility_idempotency_and_privacy():
    start = datetime(2026, 12, 25, 20, 0, tzinfo=BJ_TZ)
    with _env(start) as (pg, gateway, cfg, clock):
        enc = cfg.build_cipher()
        with pg.transaction("api") as conn:
            people = [
                resolve_or_create_user(
                    conn, cfg, openid="audit_ltr_" + str(i), now=clock.now_utc()
                )
                for i in range(5)
            ]
        buyer = people[0]
        owner = buyer["id"]
        order = create_order(
            pg,
            gateway,
            cfg,
            clock,
            buyer_user_id=owner,
            buyer_openid=buyer["openid"],
            entry_source="ORGANIC",
            seat_count=4,
            unlock_date_str="2027-12-25",
            checkout_intent="review_invites",
            agreed_after_sales=True,
        )
        result = confirm_payment_from_wx_payload(
            pg,
            cfg,
            clock,
            resource=_wx_paid_payload(order, cfg, buyer["openid"], start),
        )
        xid = result["experience_id"]

        def invitations():
            return ex.list_sent_seats(pg, clock, buyer_user_id=owner, experience_id=xid)

        def mine(uid):
            return ex.list_my_wishes(pg, clock, user_id=uid)["items"][0]

        def count(uid):
            return mine(uid)["received_notes_count"]

        def create(row, position):
            return ex.create_self_write_invite(
                pg,
                enc,
                clock,
                buyer_user_id=owner,
                seat_id=row["seat_id"],
                sender_display_name="买家",
                recipient_label="同名的朋友",
                attached_note_body="给朋友的祝愿" + str(position),
                expected_seat_version=row["seat_version"],
                confirmed_explicitly=True,
            )

        def claim(inv, idx):
            return ex.confirm_claim_invite(
                pg, enc, clock, token=inv["token"], claimer_user_id=people[idx]["id"]
            )

        ownseat = mine(owner)["my_seat_id"]
        assert invitations()["available_count"] == 3
        ex.save_wish_draft(
            pg, enc, clock, user_id=owner, seat_id=ownseat, wish_text="测试手写"
        )
        denied(
            "no AI",
            lambda: ex.confirm_seal_wish(
                pg,
                enc,
                clock,
                user_id=owner,
                seat_id=ownseat,
                confirmed_explicitly=True,
                expected_draft_version=observed_draft_version(pg, ownseat),
            ),
        )
        old = create(invitations()["seats"][0], 9)
        assert invitations()["available_count"] == 2
        ex.revoke_self_write_invite(
            pg,
            clock,
            buyer_user_id=owner,
            seat_id=old["seat_id"],
            expected_seat_version=old["seat_version"],
        )
        assert invitations()["available_count"] == 3
        denied("old withdrawn card", lambda: claim(old, 4))
        seats = invitations()["seats"]
        cards = [create(row, pos + 1) for pos, row in enumerate(seats)]
        assert invitations()["available_count"] == 0
        clock.set(start + timedelta(hours=70))
        for idx, card in enumerate(cards, 1):
            claim(card, idx)
        assert count(owner) == 0 and len(cards) == 3
        denied("another user bound card", lambda: claim(cards[0], 4))
        ai = AIGuideService(pg, enc, cfg, clock, provider=MockAIGuideProvider())
        sms = SmsReminderService(pg, enc, cfg, clock, provider=MockSmsProvider())

        def code(uid):
            sms.request_verification_code(
                user_id=uid, phone="13800000000", experience_id=xid
            )

        denied(
            "claimed without content cannot subscribe", lambda: code(people[3]["id"])
        )
        denied("nothing sealed cannot subscribe", lambda: code(owner))
        for idx, card in enumerate(cards[:2], 1):
            seat, uid = card["seat_id"], people[idx]["id"]
            ref = dict(seat_id=seat, user_id=uid)
            ai.submit_turn(
                **ref,
                request_id="independent" + str(idx),
                user_input="我想明年带家人旅行",
                finish_now=True
            )
            v = observed_draft_version(pg, seat)
            seal = dict(
                **ref,
                expected_draft_version=v,
                expected_invite_id=card["invite_id"],
                confirmed_explicitly=True
            )
            denied(
                "missing reply", lambda: ex.confirm_seal_wish(pg, enc, clock, **seal)
            )
            rv = ex.save_reply(
                pg,
                enc,
                clock,
                **ref,
                invite_id=card["invite_id"],
                expected_reply_version=0,
                expected_draft_version=v,
                body="给买家的祝愿" + str(idx),
                signature="朋友" + str(idx)
            )["reply_version"]
            denied(
                "stale reply",
                lambda: ex.confirm_seal_wish(
                    pg, enc, clock, expected_reply_version=rv - 1, **seal
                ),
            )
            assert count(owner) == idx - 1 and count(uid) == 0
            sealed = ex.confirm_seal_wish(
                pg, enc, clock, expected_reply_version=rv, **seal
            )
            again = ex.confirm_seal_wish(
                pg, enc, clock, expected_reply_version=rv, **seal
            )
            assert sealed["sealed_wish_id"] == again[
                "sealed_wish_id"
            ] and not sealed.get("blessing_card_token")
            assert count(owner) == idx and count(uid) == 1
        code(owner)
        clock.set(start + timedelta(hours=72))
        ex.cleanup_expired_experience(pg, clock, experience_id=xid)
        assert [count(u["id"]) for u in people[:4]] == [2, 1, 1, 0]

        def read(idx):
            return ex.open_experience_items(
                pg, enc, clock, experience_id=xid, user_id=people[idx]["id"]
            )

        clock.set(datetime(2027, 12, 24, 23, 59, 59, tzinfo=BJ_TZ))
        denied("one second early", lambda: read(0))
        clock.advance(seconds=1)
        denied("not a participant", lambda: read(4))
        received = read(0)
        assert len(received["received_notes"]) == 2
        assert not any("body" in n for n in received["received_notes"])
        assert mine(owner)["unread_letters"] == 2
        lid = received["received_notes"][0]["note_id"]
        reader = dict(experience_id=xid, user_id=owner, note_id=lid)
        denied(
            "wrong recipient",
            lambda: ex.read_letter(
                pg, enc, clock, **(reader | {"user_id": people[3]["id"]})
            ),
        )
        one = ex.read_letter(pg, enc, clock, **reader)
        assert one["recipient_label"] == "买家"
        assert one["body"] in ("给买家的祝愿1", "给买家的祝愿2")
        clock.advance(seconds=90)
        assert ex.read_letter(pg, enc, clock, **reader) == one
        assert mine(owner)["unread_letters"] == 1
        letter = read(1)["received_notes"][0]["note_id"]
        assert ex.read_letter(
            pg, enc, clock, experience_id=xid, user_id=people[1]["id"], note_id=letter
        )["recipient_label"] == "同名的朋友"
        assert (
            ex.read_letter(
                pg,
                enc,
                clock,
                experience_id=xid,
                user_id=people[1]["id"],
                note_id=letter,
            )["body"]
            == "给朋友的祝愿1"
        )
        req = ex.delete_own_private_content(
            pg, clock, user_id=owner, impact_acknowledged=True, experience_id=xid
        )
        assert req["status"] == "PENDING"
        assert req == ex.delete_own_private_content(
            pg, clock, user_id=owner, impact_acknowledged=True, experience_id=xid
        )
        assert (
            mine(owner)["unread_letters"] == 1 and len(read(0)["received_notes"]) == 2
        )


def test_mixed_archive_deletion_is_scoped_even_on_legacy_only_page():
    from tests.test_hope_m3_experiences import _buy_legacy_experience
    from tests.test_hope_m4_ai_sms_ops import _buy_paid
    from tests.pg_test_helper import seal_test_buyer

    with _env(datetime(2026, 12, 24, 20, tzinfo=BJ_TZ)) as (pg, gateway, cfg, clock):
        with pg.transaction() as conn:
            owner, stranger = [resolve_or_create_user(conn, cfg, openid=name, now=clock.now_utc())
                               for name in ("mixed_archive", "legacy_archive")]
        uid = owner["id"]
        old = _buy_legacy_experience(pg, gateway, cfg, clock, owner, intent="old_private")["experience_id"]
        theirs = _buy_legacy_experience(pg, gateway, cfg, clock, stranger, intent="other_private")["experience_id"]
        assert ex.list_my_wishes(pg, clock, user_id=uid)["can_delete_all_private_content"]
        clock.advance(seconds=5)
        modern = _buy_paid(pg, gateway, cfg, clock, owner, intent="modern_private")["experience_id"]
        for user, eid in [(uid, old), (uid, modern), (stranger["id"], theirs)]:
            seal_test_buyer(pg, cfg, clock, user, eid)

        legacy_page = ex.list_my_wishes(pg, clock, user_id=uid, offset=1, limit=1)
        assert [r["experience_id"] for r in legacy_page["items"]] == [old]
        assert not legacy_page["can_delete_all_private_content"]
        assert not ex.list_my_wishes(pg, clock, user_id=uid, experience_id=old)["can_delete_all_private_content"]
        assert ex.list_my_wishes(pg, clock, user_id=stranger["id"])["can_delete_all_private_content"]

        def request(eid=None):
            return ex.delete_own_private_content(pg, clock, user_id=uid, impact_acknowledged=True, experience_id=eid)

        denied("mixed whole-account deletion", request)
        denied("another owner's legacy record", lambda: request(theirs))
        with pg.transaction() as conn:
            before = conn.execute("SELECT * FROM sealed_wishes ORDER BY id").fetchall()
        receipt = request(old)
        assert receipt["status"] == "PENDING" and request(old) == receipt
        assert ex.list_my_wishes(pg, clock, user_id=uid, experience_id=old)["items"][0]["deletion_request_no"] == receipt["request_no"]
        with pg.transaction() as conn:
            assert conn.execute("SELECT user_id,experience_id,status FROM deletion_requests").fetchall() == [
                {"user_id": uid, "experience_id": old, "status": "PENDING"}]
            assert conn.execute("SELECT * FROM sealed_wishes ORDER BY id").fetchall() == before
