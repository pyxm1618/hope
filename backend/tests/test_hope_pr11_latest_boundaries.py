"""Frozen follow-up boundaries with synthetic business records only."""
from datetime import datetime, timedelta
from dataclasses import replace
import base64
import secrets

import pytest

from fastapi import HTTPException
from app.hope.clock import BJ_TZ
from app.hope.crypto import CryptoError
from app.hope.crypto_migrate import migrate_legacy_ciphertexts_to_field_aad
from app.hope.reporting import project_usage_for_connection
from app.hope.auth import resolve_or_create_user
from app.hope import experiences as ex
from tests.test_hope_m3_experiences import _setup
from tests.test_hope_m4_ai_sms_ops import _buy_paid

START=datetime(2026,12,24,20,tzinfo=BJ_TZ)

# Pure disclosure-policy tests complement real PG aggregate checks: the
# "raw cohort" has no production identities or customer information.
def _publish(**changes):
    row=dict(buyer_total=80,companion_total=80,paid_total=80,buyer_sealed=30,
        invited_sealed=20,gifted_sealed=0,due=0,opened=0,empty_companion=20,
        expired_incomplete=50,buyer_expired=30,available=10,pending_claim=10,
        claimed=40,expired_unused=10,expired_unclaimed=10,claimed_editing=10,
        claimed_expired=10,active_pairs=20,legacy_companion_total=0,
        claimed_sealed=20,legacy_buyer_total=0)
    row.update(changes)
    class SyntheticAggregates:
        def execute(self,*_args,**_kw):return self
        def fetchone(self):return row
    data=project_usage_for_connection(SyntheticAggregates(),START)
    assert not {"buyer_total","companion_total","paid_total","legacy_companion_total","legacy_buyer_total","claimed_sealed"} & set(data)
    return data

def test_v2_structural_pair_equivalence_does_not_hide_large_real_cohort():
    row=_publish()
    assert row["active_pairs"]==row["invited_sealed"]==20
    assert row["claimed"]==40 and row["available"]==10 and row["expired_unused"]==10

def test_mixed_sealed_aliases_cannot_reconstruct_legacy_singleton():
    row=_publish(buyer_total=31,paid_total=31,companion_total=31,
      buyer_sealed=0,buyer_expired=0,available=0,pending_claim=0,expired_unused=0,expired_unclaimed=0,
      empty_companion=0,claimed=30,claimed_editing=10,claimed_expired=10,
      active_pairs=10,claimed_sealed=10,invited_sealed=11,legacy_companion_total=1,expired_incomplete=10)
    assert row["invited_sealed"] is None or (row["active_pairs"] is None and (
      row["claimed"] is None or row["claimed_editing"] is None or row["claimed_expired"] is None))

@pytest.mark.parametrize("remaining",[1,9,10])
def test_financial_denominator_protects_buyer_partition(remaining):
    row=_publish(buyer_total=20+remaining,paid_total=20+remaining,buyer_sealed=10,buyer_expired=10)
    assert (row["buyer_sealed"] is not None and row["buyer_expired"] is not None)==(remaining==10)
    if remaining<10:assert row["buyer_expired"] is not None or row["expired_incomplete"] is None

@pytest.mark.parametrize("remaining",[1,9,10])
def test_financial_denominator_protects_companion_partition(remaining):
    # Last omitted group is small; all visible non-overlapping components
    # cannot remain jointly exposed through aliases of claimed or empty.
    row=_publish(companion_total=70+remaining,pending_claim=remaining)
    caps=("available","expired_unused","expired_unclaimed")
    base=[row[k] for k in caps]
    assert (row["pending_claim"] is not None)==(remaining==10)
    if remaining<10:
        assert not ((all(v is not None for v in base) or (row["empty_companion"] is not None and row["expired_unclaimed"] is not None))
            and (row["claimed"] is not None or all(row[k] is not None for k in ("claimed_editing","claimed_expired","active_pairs"))))

@pytest.mark.parametrize("kind",["old_both","new_cipher_old_hash","wrong_hash","bad_cipher","erased"])
def test_phone_rotation_verifies_identity_without_resubscribing(kind):
    with _setup(START) as (pg,gw,cfg,_,clock):
        keys=[base64.urlsafe_b64encode(secrets.token_bytes(32)).decode() for _ in range(2)]
        old=replace(cfg,encryption_keys_raw="old="+keys[0]).build_cipher()
        new=replace(cfg,encryption_keys_raw="new="+keys[1]+",old="+keys[0]).build_cipher()
        with pg.transaction() as c:u=resolve_or_create_user(c,cfg,openid="rotation-fixture",now=clock.now_utc())
        eid=_buy_paid(pg,gw,cfg,clock,u)["experience_id"]
        phone="13800138000";aad=f"sms_subscriptions:{eid}:{u['id']}:phone"
        ciphertext=(new if kind=="new_cipher_old_hash" else old).encrypt_text(phone,aad=aad)
        digest=old.hash_phone("13900139000" if kind=="wrong_hash" else phone)
        if kind=="bad_cipher":ciphertext=old.encrypt_text(phone,aad="not-this-row")
        if kind=="erased":ciphertext=""
        now=clock.now_utc()
        with pg.transaction() as c:
            row=c.execute("""INSERT INTO sms_subscriptions(experience_id,user_id,unlock_date,phone_hash,phone_encrypted,
              consented_at,created_at,updated_at,status) SELECT id,%s,unlock_date,%s,%s,%s,%s,%s,%s FROM experiences WHERE id=%s RETURNING *""",
              (u["id"],digest,ciphertext,now,now,now,"PURGED" if kind=="erased" else "ACTIVE",eid)).fetchone()
            jobs=c.execute("SELECT * FROM background_jobs ORDER BY id").fetchall()
        if kind in ("wrong_hash","bad_cipher"):
            with pytest.raises(CryptoError) as error:
                migrate_legacy_ciphertexts_to_field_aad(pg,new,clock,verify_only=True)
            assert phone not in str(error.value)
            with pytest.raises(CryptoError):
                migrate_legacy_ciphertexts_to_field_aad(pg,new,clock)
        else:
            want=0 if kind=="erased" else 1
            assert migrate_legacy_ciphertexts_to_field_aad(pg,new,clock,verify_only=True)["sms_subscriptions"]==want
            with pg.transaction() as c:assert c.execute("SELECT * FROM sms_subscriptions").fetchone()==row
            assert migrate_legacy_ciphertexts_to_field_aad(pg,new,clock)["sms_subscriptions"]==want
            assert migrate_legacy_ciphertexts_to_field_aad(pg,new,clock)["sms_subscriptions"]==0
        with pg.transaction() as c:
            post=c.execute("SELECT * FROM sms_subscriptions").fetchone()
            assert c.execute("SELECT * FROM background_jobs ORDER BY id").fetchall()==jobs
        if kind in ("wrong_hash","bad_cipher","erased"):assert post==row
        else:
            assert post["phone_hash"]==new.hash_phone(phone) and new.decrypt_text(post["phone_encrypted"],aad=aad)==phone
            assert {k:v for k,v in post.items() if k not in ("phone_hash","phone_encrypted")}=={k:v for k,v in row.items() if k not in ("phone_hash","phone_encrypted")}

def test_mixed_expired_complement_stays_hidden():
    row=_publish(legacy_buyer_total=2,legacy_companion_total=2,buyer_total=82,
                 paid_total=82,companion_total=82,expired_incomplete=52)
    assert row["expired_incomplete"] is None


def _make_order(pg,gw,cfg,clock,buyer,intent):
    from app.hope.clock import anniversary
    from app.hope.orders import create_order,confirm_payment_from_wx_payload
    from tests.test_hope_m2_commerce import _wx_paid_payload
    o=create_order(pg,gw,cfg,clock,buyer_user_id=buyer["id"],buyer_openid=buyer["openid"],
         seat_count=2,unlock_date_str=anniversary(clock.now_utc()).isoformat(),checkout_intent=intent,
         agreed_after_sales=True,entry_source="ORGANIC")
    return confirm_payment_from_wx_payload(pg,cfg,clock,resource=_wx_paid_payload(o,cfg,buyer["openid"],clock.now_bj()))["experience_id"]


@pytest.mark.parametrize("mixed",[False,True])
def test_usage_real_joint_seals_and_mixed_complement(mixed):
    from tests.pg_test_helper import guide_test_wish,observed_draft_version
    from tests.test_hope_m3_experiences import _buy_legacy_experience
    early=START-timedelta(days=4)
    with _setup(early) as (pg,gw,cfg,cipher,clock):
        cfg=replace(cfg,ai_day_attempt_budget=100000);pg.settings=cfg
        def person(name):
            with pg.transaction() as c:return resolve_or_create_user(c,cfg,openid=name,now=clock.now_utc())
        def make(n,group,legacy=False):
            buyer=person("buyer-"+group+str(n));friend=person("friend-"+group+str(n))
            eid=_buy_legacy_experience(pg,gw,cfg,clock,buyer,intent=group+str(n),unlock="2027-12-24")["experience_id"] if legacy else _make_order(pg,gw,cfg,clock,buyer,group+str(n))
            if group=="unused" or group=="available":return
            seat=ex.list_sent_seats(pg,clock,buyer_user_id=buyer["id"],experience_id=eid)["seats"][0]
            inv=ex.create_self_write_invite(pg,cipher,clock,buyer_user_id=buyer["id"],seat_id=seat["seat_id"],sender_display_name='A',
                    recipient_label='B',attached_note_body='合成祝愿',expected_seat_version=seat.get("seat_version"),confirmed_explicitly=True)
            if group in ("pending","unclaimed"):return
            ex.confirm_claim_invite(pg,cipher,clock,token=inv["token"],claimer_user_id=friend["id"],claimer_display_name='B')
            if group in ("claimed_expired","claimed_editing"):return
            sid=seat["seat_id"]
            if legacy:
                ex.save_wish_draft(pg,cipher,clock,user_id=friend["id"],seat_id=sid,wish_text='合成旧愿望')
                ex.confirm_seal_wish(pg,cipher,clock,user_id=friend["id"],seat_id=sid,
                    expected_draft_version=observed_draft_version(pg,sid),confirmed_explicitly=True)
            else:
                v=guide_test_wish(pg,cfg,clock,friend["id"],sid)
                rv=ex.save_reply(pg,cipher,clock,user_id=friend["id"],seat_id=sid,invite_id=inv["invite_id"],
                    expected_draft_version=v,expected_reply_version=0,body='合成回赠',signature='B')["reply_version"]
                ex.confirm_seal_wish(pg,cipher,clock,user_id=friend["id"],seat_id=sid,expected_draft_version=v,
                    expected_invite_id=inv["invite_id"],expected_reply_version=rv,confirmed_explicitly=True)
        for group in (("claimed_expired",) if mixed else ("unused","unclaimed","claimed_expired")):
            for n in range(10):make(n,group)
        clock.set(START)
        for group in (("claimed_editing","sealed") if mixed else ("available","pending","claimed_editing","sealed")):
            for n in range(20 if not mixed and group=="sealed" else 10):make(n,group)
        if mixed:make(0,"legacy_sealed",legacy=True)
        with pg.transaction() as c:
            data=project_usage_for_connection(c,clock.now_utc())
            assert c.execute("SELECT count(*) n FROM sealed_notes WHERE status='BOUND'").fetchone()["n"]==(21 if mixed else 40)
        if mixed:
            assert data["invited_sealed"] is None
        else:
            assert data["active_pairs"]==data["invited_sealed"]==20
            assert data["claimed"]==40


@pytest.mark.skipif(__import__("os").getenv("HOPE_BROWSER_SMOKE")!="1",reason="requires local Chromium")
def test_completed_receipt_can_submit_another_request_on_real_mobile():
    from tests.test_hope_h5_browser_smoke import local_browser_server
    from app.hope.privacy_cases import scoped_delete
    with local_browser_server() as (clock,run):
        state=run.app.state;cfg=state.hope_cfg;pg=state.hope_pg;cipher=cfg.build_cipher()
        with pg.transaction() as c:buyer=resolve_or_create_user(c,cfg,openid="delete-repeat-owner",now=clock.now_utc())
        a,b=[_buy_paid(pg,state.hope_pay_gw,cfg,clock,buyer,intent="two-"+str(n))["experience_id"] for n in range(2)]
        def invite(eid,memo):
            seat=ex.list_sent_seats(pg,clock,buyer_user_id=buyer["id"],experience_id=eid)["seats"][0]
            return ex.create_self_write_invite(pg,cipher,clock,buyer_user_id=buyer["id"],seat_id=seat["seat_id"],
                sender_display_name="A",recipient_label="B",attached_note_body="合成祝愿",buyer_private_memo=memo,
                expected_seat_version=seat["seat_version"],confirmed_explicitly=True)
        old=invite(a,"旧私人备注");other=invite(b,"另一笔私人备注")
        first=ex.delete_own_private_content(pg,clock,user_id=buyer["id"],experience_id=a,impact_acknowledged=True)
        with pg.transaction() as c:
            scoped_delete(c,uid=buyer["id"],eid=a,request_no=first["request_no"],now=clock.now_utc(),actor="fixture")
        clock.advance(seconds=1)
        # Completion itself voided the unclaimed card and released the seat.
        assert ex.preview_self_write_invite(pg,clock,token=old["token"],viewer_user_id=buyer["id"])["status"]=="REVOKED"
        with pytest.raises(HTTPException) as stale:
            ex.revoke_self_write_invite(pg,clock,buyer_user_id=buyer["id"],seat_id=old["seat_id"],expected_seat_version=old["seat_version"])
        assert stale.value.status_code==409
        latest=invite(a,"新的独立私人备注")
        run("hope_pr11_repeat_privacy.cjs",HOPE_OLD_DELETE_RECEIPT=first["request_no"],
            HOPE_EXPECT_DELETE_EXPERIENCE_ID=str(a))
        repeated=ex.delete_own_private_content(pg,clock,user_id=buyer["id"],experience_id=a,impact_acknowledged=True)
        with pg.transaction() as c:
            requests=c.execute("SELECT request_no,status FROM deletion_requests WHERE user_id=%s AND experience_id=%s ORDER BY id",(buyer["id"],a)).fetchall()
            assert [q["status"] for q in requests]==["COMPLETED","PENDING"]
            assert requests[0]["request_no"]!=requests[1]["request_no"]==repeated["request_no"]
            assert c.execute("SELECT buyer_private_memo_encrypted FROM seats WHERE id=%s",(latest["seat_id"],)).fetchone()["buyer_private_memo_encrypted"]
            scoped_delete(c,uid=buyer["id"],eid=a,request_no=requests[1]["request_no"],now=clock.now_utc(),actor="fixture")
            assert c.execute("SELECT buyer_private_memo_encrypted FROM seats WHERE id=%s",(latest["seat_id"],)).fetchone()["buyer_private_memo_encrypted"]==""
            assert c.execute("SELECT buyer_private_memo_encrypted FROM seats WHERE id=%s",(other["seat_id"],)).fetchone()["buyer_private_memo_encrypted"]
