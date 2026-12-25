import os
import pytest
from datetime import datetime
from app.hope.auth import resolve_or_create_user
from app.hope.clock import BJ_TZ
from app.hope.config import ATTEMPTS_PER_PERSON
from app.hope.ai_guide import AIGuideService, MockAIGuideProvider
from app.hope import experiences as ex
from app.hope.orders import create_order, confirm_payment_from_wx_payload
from tests.test_hope_m2_commerce import _wx_paid_payload
from tests.pg_test_helper import observed_draft_version
from tests.test_hope_h5_browser_smoke import local_browser_server


@pytest.mark.skipif(
    os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="requires local Chromium"
)
def test_frozen_multiple_letters_and_empty_gifts():
    with local_browser_server(ai_day_attempt_budget=16 * ATTEMPTS_PER_PERSON) as (clock, run):
        start = datetime(2026, 12, 31, 21, 30, tzinfo=BJ_TZ)
        clock.set(start)
        state = run.app.state
        pg = state.hope_pg
        cfg = state.hope_cfg
        gw = state.hope_pay_gw
        enc = cfg.build_cipher()
        with pg.transaction("api") as conn:
            buyer, f1, f2, zero = [
                resolve_or_create_user(conn, cfg, openid=who, now=clock.now_utc())
                for who in (
                    "folio-multi-buyer",
                    "folio-multi-f1",
                    "folio-multi-f2",
                    "folio-multi-zero",
                )
            ]
        guide = AIGuideService(pg, enc, cfg, clock, provider=MockAIGuideProvider())

        def purchase(u, n):
            order = create_order(
                pg,
                gw,
                cfg,
                clock,
                buyer_user_id=u["id"],
                buyer_openid=u["openid"],
                entry_source="ORGANIC",
                seat_count=n,
                unlock_date_str="2027-12-31",
                checkout_intent="audit_multi_" + u["openid"],
                agreed_after_sales=True,
            )
            return confirm_payment_from_wx_payload(
                pg,
                cfg,
                clock,
                resource=_wx_paid_payload(order, cfg, u["openid"], start),
            )["experience_id"]

        def own_seal(u, xid):
            seat = ex.list_my_wishes(pg, clock, user_id=u["id"])["items"][0][
                "my_seat_id"
            ]
            guide.submit_turn(
                seat_id=seat,
                user_id=u["id"],
                request_id="own_multi",
                user_input="我希望家人健康",
                finish_now=True,
            )
            ex.confirm_seal_wish(
                pg,
                enc,
                clock,
                seat_id=seat,
                user_id=u["id"],
                expected_draft_version=observed_draft_version(pg, seat),
                confirmed_explicitly=True,
            )

        xid = purchase(buyer, 6)
        own_seal(buyer, xid)
        zero_id = purchase(zero, 2)
        own_seal(zero, zero_id)

        def sent():
            return ex.list_sent_seats(
                pg, clock, buyer_user_id=buyer["id"], experience_id=xid
            )

        cards = []
        for i, rec in enumerate(("阿宁", "妈妈", "待领朋友")):
            row = [s for s in sent()["seats"] if s["available"]][0]
            card = ex.create_self_write_invite(
                pg,
                enc,
                clock,
                buyer_user_id=buyer["id"],
                seat_id=row["seat_id"],
                sender_display_name="小林",
                recipient_label=rec,
                attached_note_body="测试祝愿" + str(i + 1),
                expected_seat_version=row["seat_version"],
                confirmed_explicitly=True,
            )
            cards.append(card)
        for i, (card, user) in enumerate(zip(cards[:2], (f1, f2)), 1):
            s = card["seat_id"]
            u = user["id"]
            ex.confirm_claim_invite(
                pg,
                enc,
                clock,
                token=card["token"],
                claimer_user_id=u,
                claimer_display_name=("阿宁", "妈妈")[i - 1],
            )
            guide.submit_turn(
                seat_id=s,
                user_id=u,
                request_id="multi_guide",
                user_input="我想多留一点时间给自己",
                finish_now=True,
            )
            version = observed_draft_version(pg, s)
            reply = ex.save_reply(
                pg,
                enc,
                clock,
                seat_id=s,
                user_id=u,
                invite_id=card["invite_id"],
                expected_reply_version=0,
                expected_draft_version=version,
                body="合成回信" + str(i),
                signature=("阿宁", "妈妈")[i - 1],
            )
            ex.confirm_seal_wish(
                pg,
                enc,
                clock,
                seat_id=s,
                user_id=u,
                expected_draft_version=version,
                expected_invite_id=card["invite_id"],
                expected_reply_version=reply["reply_version"],
                confirmed_explicitly=True,
            )
        # One and three actual replies, independently of the preserved exact
        # two-reply/report fixture and the zero-reply buyer above.
        for label, count in (("single", 1), ("triple", 3)):
            with pg.transaction("api") as conn:
                owner = resolve_or_create_user(conn, cfg, openid=f"folio-{label}-buyer", now=clock.now_utc())
                friends = [resolve_or_create_user(conn, cfg, openid=f"folio-{label}-friend-{i}", now=clock.now_utc()) for i in range(count)]
            oid = purchase(owner, count + 1)
            own_seal(owner, oid)
            for i, friend in enumerate(friends, 1):
                row = next(x for x in ex.list_sent_seats(pg, clock, buyer_user_id=owner["id"], experience_id=oid)["seats"] if x["available"])
                name = f"同学{i}"
                card = ex.create_self_write_invite(
                    pg, enc, clock, buyer_user_id=owner["id"],
                    seat_id=row["seat_id"], sender_display_name="小林",
                    recipient_label=name, attached_note_body="测试祝愿",
                    expected_seat_version=row["seat_version"], confirmed_explicitly=True,
                )
                sid, uid = card["seat_id"], friend["id"]
                ex.confirm_claim_invite(pg, enc, clock, token=card["token"], claimer_user_id=uid, claimer_display_name=name)
                guide.submit_turn(seat_id=sid,user_id=uid,request_id="count_guide",user_input="我想多留一点时间给自己",finish_now=True)
                version = observed_draft_version(pg, sid)
                reply = ex.save_reply(pg,enc,clock,seat_id=sid,user_id=uid,invite_id=card["invite_id"],
                    expected_reply_version=0,expected_draft_version=version,body=f"合成独立回信{i}",signature=name)
                ex.confirm_seal_wish(pg,enc,clock,seat_id=sid,user_id=uid,
                    expected_draft_version=version,expected_invite_id=card["invite_id"],
                    expected_reply_version=reply["reply_version"],confirmed_explicitly=True)
        run("hope_frozen_multiletter.cjs", HOPE_PHASE="sent", HOPE_XID=str(xid))
        clock.set(datetime(2027, 12, 31, 0, 0, tzinfo=BJ_TZ))
        # No external calls: fail only the public high-resolution image.
        run("hope_frozen_multiletter.cjs", HOPE_PHASE="gift-degraded", HOPE_XID=str(xid))
        run("hope_frozen_multiletter.cjs", HOPE_PHASE="gift-degraded-right", HOPE_XID=str(xid))
        run("hope_frozen_multiletter.cjs", HOPE_PHASE="gift-degraded-both", HOPE_XID=str(xid))
        run("hope_frozen_multiletter.cjs", HOPE_PHASE="gift-counts", HOPE_XID=str(xid))
        run("hope_frozen_multiletter.cjs", HOPE_PHASE="read", HOPE_XID=str(xid))
        with pg.transaction("api") as conn:
            reports = conn.execute("""SELECT reporter_user_id,target_type,target_id FROM content_reports ORDER BY id""").fetchall()
            notes = conn.execute("""SELECT id FROM sealed_notes WHERE recipient_user_id=%s AND experience_id=%s AND status='BOUND' ORDER BY id""", (buyer["id"], xid)).fetchall()
            assert len(reports) == len(notes) == 2
            assert {row["target_id"] for row in reports} == {row["id"] for row in notes}
            assert all(row["reporter_user_id"] == buyer["id"] and row["target_type"] == "SEALED_NOTE" for row in reports)
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as denied:
            ex.submit_content_report(pg, clock, reporter_user_id=zero["id"], target_type="SEALED_NOTE",
                                     target_id=notes[0]["id"], reason="合成非收件人反例")
        assert denied.value.status_code == 404
