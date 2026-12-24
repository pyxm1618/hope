"""Optional end-to-end test of the J social states with synthetic identities and clock."""

from datetime import date, datetime
from fastapi import HTTPException
import pytest
from tests.test_hope_h5_browser_smoke import local_browser_server, pytestmark
from tests.test_hope_m3_experiences import _buy_legacy_experience
from tests.pg_test_helper import observed_draft_version
from app.hope.auth import resolve_or_create_user
from app.hope.clock import BJ_TZ
from app.hope import experiences as ex
def test_hope_j_friends_browser():
    with local_browser_server() as (clock, run):
        state=run.app.state; cfg=state.hope_cfg; pg=state.hope_pg; c=cfg.build_cipher()
        with pg.transaction("api") as con:
            buyer=resolve_or_create_user(con,cfg,openid="friends-j-buyer",now=clock.now_utc())
        order=_buy_legacy_experience(pg,state.hope_pay_gw,cfg,clock,buyer,seat_count=5)
        exp=order["experience_id"]; own=ex.list_my_wishes(pg,clock,user_id=buyer["id"])["items"][0]["my_seat_id"]
        ss=ex.list_sent_seats(pg,clock,buyer_user_id=buyer["id"],experience_id=exp)["seats"]
        inv=ex.create_self_write_invite(pg,c,clock,buyer_user_id=buyer["id"],seat_id=ss[0]["seat_id"],sender_display_name="小林",recipient_label="阿宁",attached_note_body="朋友不能提前看到的便笺")
        inv2=ex.create_self_write_invite(pg,c,clock,buyer_user_id=buyer["id"],seat_id=ss[1]["seat_id"],sender_display_name="小林",recipient_label="小满")
        ex.save_wish_draft(pg,c,clock,user_id=buyer["id"],seat_id=own,wish_text="不应提前展示的愿望")
        seal=ex.confirm_seal_wish(pg,c,clock,user_id=buyer["id"],seat_id=own,confirmed_explicitly=True,expected_draft_version=observed_draft_version(pg,own))
        gift=ex.seal_gifted_wish(pg,c,clock,buyer_user_id=buyer["id"],seat_id=ss[2]["seat_id"],author_display_name="小林",recipient_label="阿川",body="希望你去看海",buyer_private_memo="")
        script="hope_j_friends.cjs"
        env=dict(INV=inv["token"],OLD=inv2["token"],GIFT=gift["card_token"],BLESS=seal["blessing_card_token"])
        run(script,**env,PHASE="write")
        clock.set(datetime(2026,12,26,1,0,tzinfo=BJ_TZ)); run(script,**env,PHASE="late")
        clock.set(datetime(2027,12,24,0,0,tzinfo=BJ_TZ)); run(script,**env,PHASE="open")

def test_j_sent_seat_shortcut_uses_authorized_seat_not_display_name():
    with local_browser_server() as (clock,run):
        state=run.app.state;cfg=state.hope_cfg;pg=state.hope_pg;c=cfg.build_cipher()
        with pg.transaction("api") as con:
            users=[resolve_or_create_user(con,cfg,openid="friends-j-stamp-"+s,now=clock.now_utc()) for s in ("buyer","one","two")]
        exp=_buy_legacy_experience(pg,state.hope_pay_gw,cfg,clock,users[0],seat_count=3)["experience_id"]
        seats=ex.list_sent_seats(pg,clock,buyer_user_id=users[0]["id"],experience_id=exp)["seats"]
        for user,seat in zip(users[1:],seats):
            invite=ex.create_self_write_invite(pg,c,clock,buyer_user_id=users[0]["id"],seat_id=seat["seat_id"],sender_display_name="我",recipient_label="同名")
            ex.confirm_claim_invite(pg,c,clock,token=invite["token"],claimer_user_id=user["id"],claimer_display_name="同名")
        run("hope_j_friends.cjs",PHASE="seat-note",TARGET=str(users[2]["id"]))
        rows=ex.list_sent_seats(pg,clock,buyer_user_id=users[0]["id"],experience_id=exp)["seats"]
        assert [r["sent_own_note"] for r in rows]==[False,True]


@pytest.mark.parametrize("eligible,duplicate", [(1, False), (2, False), (2, True)],
                         ids=["one-claimed", "two-claimed", "same-name"])
def test_j_share_confirmation_only_lists_real_eligible_recipients(eligible, duplicate):
    with local_browser_server() as (clock,run):
        state=run.app.state;cfg=state.hope_cfg;pg=state.hope_pg;c=cfg.build_cipher()
        clock.set(datetime(2026,12,31,21,30,tzinfo=BJ_TZ))
        with pg.transaction("api") as con:
            buyer,first,second=[resolve_or_create_user(con,cfg,openid="friends-j-share-list-"+suffix,now=clock.now_utc())
                              for suffix in ("buyer","first","second")]
        exp=_buy_legacy_experience(pg,state.hope_pay_gw,cfg,clock,buyer,seat_count=eligible+2)["experience_id"]
        seats=ex.list_sent_seats(pg,clock,buyer_user_id=buyer["id"],experience_id=exp)["seats"]
        claimed=(first,None) if eligible==1 else (first,second,None)
        for seat,name,recipient in zip(seats,("阿宁","阿宁" if duplicate else "小满","不应展示的未领人"),claimed):
            inv=ex.create_self_write_invite(pg,c,clock,buyer_user_id=buyer["id"],seat_id=seat["seat_id"],
                                          sender_display_name="小林",recipient_label=name)
            if recipient:
                ex.confirm_claim_invite(pg,c,clock,token=inv["token"],claimer_user_id=recipient["id"],claimer_display_name=name)
        run("hope_j_friends.cjs", PHASE="duplicate-name" if duplicate else "share-list",
            TARGET=str(second["id"] if duplicate else first["id"]), ELIGIBLE=str(eligible))


def test_j_live_reply_and_sealed_note_choose_real_same_name_seat():
    with local_browser_server() as (clock,run):
        app=run.app.state;cfg=app.hope_cfg;pg=app.hope_pg;c=cfg.build_cipher()
        clock.set(datetime(2026,12,31,21,30,tzinfo=BJ_TZ))
        with pg.transaction('api') as con:
            buyer,sharer,viewer,second=[resolve_or_create_user(con,cfg,openid='j-live-picker-'+k,now=clock.now_utc())
                for k in ('buyer','sharer','viewer','two')]
        exp=_buy_legacy_experience(pg,app.hope_pay_gw,cfg,clock,buyer,seat_count=4,unlock='2027-12-31')['experience_id']
        seats=ex.list_sent_seats(pg,clock,buyer_user_id=buyer['id'],experience_id=exp)['seats']
        for seat,participant,name in zip(seats,(sharer,viewer,second),('小林','阿宁','小林')):
            inv=ex.create_self_write_invite(pg,c,clock,buyer_user_id=buyer['id'],seat_id=seat['seat_id'],
                sender_display_name='合成购买人',recipient_label=name)
            ex.confirm_claim_invite(pg,c,clock,token=inv['token'],claimer_user_id=participant['id'],claimer_display_name=name)
        sid=seats[0]['seat_id']
        ex.save_wish_draft(pg,c,clock,user_id=sharer['id'],seat_id=sid,wish_text='毕业前，我想在台上\n唱完自己写的那首歌。')
        ex.share_sentence_with_companion(pg,c,clock,author_user_id=sharer['id'],seat_id=sid,target_user_id=viewer['id'],
            expected_draft_version=observed_draft_version(pg,sid))
        run('hope_j_friends.cjs',PHASE='reply-picker',TARGET=str(second['id']),INDEX=str(seats[2]['seat_index']),
            OWN_SEAT=str(seats[1]['seat_id']))
        as_author=ex.list_my_wishes(pg,clock,user_id=sharer['id'])['items'][0]
        as_recipient=ex.list_my_wishes(pg,clock,user_id=second['id'])['items'][0]
        assert (as_author['received_notes_count'],as_recipient['received_notes_count'])==(0,1)
        replies=ex.list_live_shared_sentences_for_target(pg,c,clock,viewer_user_id=viewer['id'],experience_id=exp)[0]['responses']
        assert [reply['body'] for reply in replies]==['演出那天，\n记得给我留个位置。']


def test_j_invite_note_cta_claims_only_on_confirmation_then_opens_real_composer():
    with local_browser_server() as (clock,run):
        app=run.app.state;cfg=app.hope_cfg;pg=app.hope_pg;c=cfg.build_cipher()
        with pg.transaction('api') as con:
            buyer=resolve_or_create_user(con,cfg,openid='j-invite-paid-note-buyer',now=clock.now_utc())
        exp=_buy_legacy_experience(pg,app.hope_pay_gw,cfg,clock,buyer,seat_count=2)['experience_id']
        seat=ex.list_sent_seats(pg,clock,buyer_user_id=buyer['id'],experience_id=exp)['seats'][0]
        inv=ex.create_self_write_invite(pg,c,clock,buyer_user_id=buyer['id'],seat_id=seat['seat_id'],
            sender_display_name='这只是邀请署名',recipient_label='阿宁')
        run('hope_j_friends.cjs',PHASE='invite-first-note',INV=inv['token'],TARGET=str(buyer['id']))
        assert ex.list_sent_seats(pg,clock,buyer_user_id=buyer['id'],experience_id=exp)['seats'][0]['is_used']
        assert ex.list_my_wishes(pg,clock,user_id=buyer['id'])['items'][0]['received_notes_count']==1

def test_j_blessing_receipt_uses_authoritative_opening_year():
    cases=(
        ("same",datetime(2026,6,30,21,30,tzinfo=BJ_TZ),"2026-12-31","你的话，到开封日送达。",False),
        ("next",datetime(2026,12,31,21,30,tzinfo=BJ_TZ),"2027-12-31","你的话，明年送达。",False),
        ("later",datetime(2026,12,31,21,30,tzinfo=BJ_TZ),"2028-12-31","你的话，到开封日送达。",False),
        ("older-server",datetime(2026,12,31,21,30,tzinfo=BJ_TZ),"2027-12-31","你的话，到开封日送达。",True),
    )
    with local_browser_server() as (clock,run):
        app=run.app.state;cfg=app.hope_cfg;pg=app.hope_pg;c=cfg.build_cipher()
        for label,when,unlock,title,legacy in cases:
            clock.set(when)
            with pg.transaction("api") as con:
                buyer=resolve_or_create_user(con,cfg,openid="j-blessing-calendar-"+label,now=clock.now_utc())
            exp=_buy_legacy_experience(pg,app.hope_pay_gw,cfg,clock,buyer,unlock=unlock,intent="cal_"+label)["experience_id"]
            entry=next(x for x in ex.list_my_wishes(pg,clock,user_id=buyer["id"])["items"] if x["experience_id"]==exp)
            seat=entry["my_seat_id"]
            ex.save_wish_draft(pg,c,clock,user_id=buyer["id"],seat_id=seat,wish_text="仅用于祝福回执复核")
            seal=ex.confirm_seal_wish(pg,c,clock,user_id=buyer["id"],seat_id=seat,confirmed_explicitly=True,
                expected_draft_version=observed_draft_version(pg,seat))
            days=(date.fromisoformat(unlock)-when.date()).days
            run("hope_j_friends.cjs",PHASE="blessing-calendar",BLESS=seal["blessing_card_token"],
                CALENDAR=label,TITLE=title,LEGACY="1" if legacy else "0",DAYS=str(days),WHEN=unlock)
            after=next(x for x in ex.list_my_wishes(pg,clock,user_id=buyer["id"])["items"] if x["experience_id"]==exp)
            assert after["blessing_count"]==1


def test_j_opened_gift_describes_recipient_binding_and_viewer_role():
    with local_browser_server() as (clock, run):
        state = run.app.state
        cfg, pg = state.hope_cfg, state.hope_pg
        cipher = cfg.build_cipher()
        with pg.transaction("api") as conn:
            buyer, recipient, companion = [
                resolve_or_create_user(conn, cfg, openid="friends-j-scope-"+name, now=clock.now_utc())
                for name in ("author", "recipient", "companion")
            ]
        exp = _buy_legacy_experience(pg, state.hope_pay_gw, cfg, clock, buyer, seat_count=3)["experience_id"]
        first, second = ex.list_sent_seats(pg, clock, buyer_user_id=buyer["id"], experience_id=exp)["seats"]
        gift = ex.seal_gifted_wish(pg, cipher, clock, buyer_user_id=buyer["id"], seat_id=first["seat_id"],
            author_display_name="小林", recipient_label="阿川", body="这是一封合成礼物。", buyer_private_memo="")
        invite = ex.create_self_write_invite(pg, cipher, clock, buyer_user_id=buyer["id"],
            seat_id=second["seat_id"], sender_display_name="小林", recipient_label="同组朋友")
        ex.confirm_claim_invite(pg, cipher, clock, token=invite["token"], claimer_user_id=companion["id"],
            claimer_display_name="同组朋友")
        def gifts(user):
            return ex.open_experience_items(pg, cipher, clock, user_id=user["id"], experience_id=exp)["gifts"]
        for member in (buyer, companion):
            with pytest.raises(HTTPException) as locked:
                gifts(member)
            assert locked.value.status_code == 403
        preview = ex.preview_gift_card(pg, clock, card_token=gift["card_token"], viewer_user_id=recipient["id"])
        assert "body" not in preview
        clock.set(datetime(2027, 12, 24, 0, 0, tzinfo=BJ_TZ))
        # A recipient label, an unused claim and group membership are not a binding.
        reissued = ex.reissue_gift_card(pg, clock, buyer_user_id=buyer["id"], gift_id=gift["gift_id"])
        claim = ex.apply_for_gift_claim(pg, clock, card_token=reissued["card_token"],
            applicant_user_id=recipient["id"], applicant_display_name="阿川")
        assert not gifts(buyer)[0]["is_bound"] and not gifts(companion)
        run("hope_j_friends.cjs", PHASE="opened-gift-scope", VIEWER="author", BOUND="0")
        ex.confirm_gift_claim(pg, clock, buyer_user_id=buyer["id"], claim_request_id=claim["claim_request_id"],
            verify_code=claim["verify_code"])
        assert [(gifts(user)[0]["role"], gifts(user)[0]["is_bound"]) for user in (buyer, recipient)] == [
            ("AUTHOR", True), ("RECIPIENT", True)]
        assert not gifts(companion)
        for viewer in ("author", "recipient"):
            run("hope_j_friends.cjs", PHASE="opened-gift-scope", VIEWER=viewer, BOUND="1")
