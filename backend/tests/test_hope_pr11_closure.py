"""Five specific final-review scenarios. PostgreSQL and all upstream responses are synthetic."""
import base64
from dataclasses import replace
from datetime import datetime,timedelta
from uuid import uuid4

import httpx
import pytest

from app.hope import experiences as ex
from app.hope.auth import resolve_or_create_user
from app.hope.clock import BJ_TZ, anniversary
from app.hope.crypto import CryptoError
from app.hope.crypto_migrate import migrate_legacy_ciphertexts_to_field_aad
from app.hope.reporting import project_usage_for_connection
from app.hope.wechat_reminder import TemplateProvider, WechatReminders
from app.hope.worker import run_worker_cycle
from tests.test_hope_m3_experiences import _setup,_buy_legacy_experience
from tests.test_hope_m4_ai_sms_ops import _buy_paid
from tests.test_hope_wechat_reminder import setup,choice,synthetic_provider
from tests.test_hope_wechat_once import attach,begin,back,read
from scripts import replay_privacy_recovery as recovery

START=datetime(2026,12,24,20,tzinfo=BJ_TZ)

def users(pg,cfg,clock,*keys):
    with pg.transaction() as c:
        return [resolve_or_create_user(c,cfg,openid=k,now=clock.now_utc()) for k in keys]

def test_active_legacy_gift_rekey_keeps_the_same_code():
    with _setup(START) as (pg,gw,cfg,_,clock):
        import secrets
        key1,key2=(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode() for _ in range(2))
        cfg=replace(cfg,encryption_keys_raw="old="+key1)
        pg.settings=cfg
        cipher=cfg.build_cipher()
        a,b=users(pg,cfg,clock,'gift-author','gift-recipient')
        eid=_buy_legacy_experience(pg,gw,cfg,clock,a)["experience_id"]
        seat=ex.list_sent_seats(pg,clock,buyer_user_id=a["id"],experience_id=eid)["seats"][0]["seat_id"]
        gift=ex.seal_gifted_wish(pg,cipher,clock,buyer_user_id=a["id"],seat_id=seat,
             author_display_name="A",recipient_label="B",buyer_private_memo="",body="合成礼物")
        args=dict(card_token=gift["card_token"],applicant_user_id=b["id"])
        proof=ex.apply_for_gift_claim(pg,clock,**args)
        # Existing error budget/expiry are business metadata, not key material.
        wrong="000000" if proof["verify_code"]!="000000" else "111111"
        from fastapi import HTTPException
        with pytest.raises(HTTPException):
            ex.confirm_gift_claim(pg,clock,buyer_user_id=a["id"],claim_request_id=proof["claim_request_id"],verify_code=wrong)
        pg.settings=replace(cfg,encryption_keys_raw="new="+key2+",old="+key1)
        new=pg.settings.build_cipher()
        assert sum(migrate_legacy_ciphertexts_to_field_aad(pg,new,clock,verify_only=True).values())>0
        counts=migrate_legacy_ciphertexts_to_field_aad(pg,new,clock)
        assert counts["gifted_wishes"] and counts["gift_claim_requests"]==1
        assert not any(migrate_legacy_ciphertexts_to_field_aad(pg,new,clock,verify_only=True).values())
        with pg.transaction() as c:
            assert c.execute("SELECT failed_attempts FROM gift_claim_requests").fetchone()["failed_attempts"]==1
        with pg.transaction() as c:
            original=c.execute("SELECT verify_code FROM gift_claim_requests").fetchone()["verify_code"]
            c.execute("UPDATE gift_claim_requests SET verify_code=%s",("v1:new:"+"0"*64,))
        with pytest.raises(CryptoError):
            migrate_legacy_ciphertexts_to_field_aad(pg,new,clock,verify_only=True)
        with pg.transaction() as c:
            c.execute("UPDATE gift_claim_requests SET verify_code=%s",(original,))
        pg.settings=replace(cfg,encryption_keys_raw="new="+key2)
        assert ex.apply_for_gift_claim(pg,clock,**args)==proof
        ex.confirm_gift_claim(pg,clock,buyer_user_id=a["id"],claim_request_id=proof["claim_request_id"],verify_code=proof["verify_code"])

def test_mixed_empty_seat_counts_protect_the_legacy_complement():
    from app.hope.config import ATTEMPTS_PER_PERSON
    with _setup(START) as (pg,gw,cfg,_,clock):
        cfg=replace(cfg,ai_day_attempt_budget=12 * 2 * ATTEMPTS_PER_PERSON)
        pg.settings=cfg
        for i in range(12):
            a=users(pg,cfg,clock,f'earlier-{i}')[0]
            if i<2:_buy_legacy_experience(pg,gw,cfg,clock,a,intent=f'mixed-{i}')
            else:_buy_paid(pg,gw,cfg,clock,a,intent=f'mixed-{i}')
        clock.advance(days=4)
        for i in range(10):
            a=users(pg,cfg,clock,f'later-{i}')[0]
            from app.hope.orders import create_order,confirm_payment_from_wx_payload
            order=create_order(pg,gw,cfg,clock,buyer_user_id=a["id"],buyer_openid=a["openid"],
                 seat_count=2,unlock_date_str=anniversary(clock.now_utc()).isoformat(),checkout_intent=f"mixed2-{i}",
                 agreed_after_sales=True,entry_source="ORGANIC")
            confirm_payment_from_wx_payload(pg,cfg,clock,resource={"appid":cfg.wx_appid,"mchid":cfg.wxpay_mchid,
                 "out_trade_no":order["out_trade_no"],"transaction_id":f"TX_{order['out_trade_no']}","trade_state":"SUCCESS","payer":{"openid":a["openid"]},
                 "amount":{"total":order["amount_fen"],"payer_total":order["amount_fen"],"currency":"CNY"},
                 "success_time":clock.now_bj().isoformat()})
        with pg.transaction() as c:
            row=project_usage_for_connection(c,clock.now_utc())
            # 22 companion seats are observable from financial orders.
            # Two V2 cells equal to ten also reconstruct the two V1
            # seats even if the cross-version empty total is hidden.
            assert row["empty_companion"] is None
            assert row["available"] is None or row["expired_unused"] is None

@pytest.mark.parametrize("mode,which",[("ordinary","template"),("ordinary","following"),("once","template")])
def test_expired_preflight_token_refresh_once_before_midnight(setup,mode,which):
    state,client,clock,path=setup
    calls=dict(tokens=0,sent=0,following=1,approved=True,reply={"errcode":0,"msgid":456})
    service=attach(state,{}) if mode=="once" else state.wechat_reminders
    if mode!="once":
        service.provider=synthetic_provider(state.hope_cfg,calls)
        service.heartbeat()
    old=service.provider;template={k:old.profile[k] for k in ("template_id","title","content")}
    sent=[];tokens=[];checks=[];expire=False
    def endpoint(req):
        nonlocal expire
        p=req.url.path
        if p.endswith("/stable_token"):
            tokens.append("fixture-new" if expire else "fixture-old")
            return httpx.Response(200,json={"access_token":tokens[-1],"expires_in":7200})
        token=req.url.params["access_token"]
        if p.endswith("/get_all_private_template"):
            checks.append(("template",token))
            if expire and which=="template" and token=="fixture-old":return httpx.Response(200,json={"errcode":42001})
            return httpx.Response(200,json={"template_list":[template]})
        if p.endswith("/user/info"):
            checks.append(("following",token))
            if expire and which=="following" and token=="fixture-old":return httpx.Response(200,json={"errcode":42001})
            return httpx.Response(200,json={"openid":"fixture-owner","subscribe":1})
        assert req.method=="POST" and "message/template/" in p
        sent.append(token)
        return httpx.Response(200,json={"errcode":0,"msgid":123} if mode=="ordinary" else {"errcode":0,"errmsg":"ok"})
    service.provider=TemplateProvider(old.cfg,old.profile,transport=httpx.MockTransport(endpoint))
    service.heartbeat()
    if mode=="once":assert read(client,back(client,begin(client,path)))=="CONFIRMED"
    else:assert client.post(path,json=choice).status_code==200
    clock.set(datetime(2027,12,24,23,59,tzinfo=BJ_TZ))
    expire=True;service.provider.template_expires=service.provider.template_retry=0
    assert service.dispatch_one() and sent==["fixture-new"]
    assert tokens==["fixture-old","fixture-new"]
    assert [(a,b) for a,b in checks if a==which][-2:]==[(which,"fixture-old"),(which,"fixture-new")]
    assert not service.dispatch_one()

def test_legacy_delete_own_revokes_reminder_but_not_the_received_letter():
    with _setup(START) as (pg,gw,cfg,cipher,clock):
        a,b=users(pg,cfg,clock,"fixture-owner","other-author")
        eid=_buy_legacy_experience(pg,gw,cfg,clock,b)["experience_id"]
        s=ex.list_sent_seats(pg,clock,buyer_user_id=b["id"],experience_id=eid)["seats"][0]["seat_id"]
        inv=ex.create_self_write_invite(pg,cipher,clock,buyer_user_id=b["id"],seat_id=s,sender_display_name="B")
        ex.confirm_claim_invite(pg,cipher,clock,token=inv["token"],claimer_user_id=a["id"],claimer_display_name="A")
        ex.send_sealed_note(pg,cipher,clock,experience_id=eid,sender_user_id=b["id"],recipient_user_id=a["id"],sender_display_name="B",body="合成来信")
        calls=dict(tokens=0,sent=0,following=1,approved=True,reply={"errcode":0,"msgid":123})
        service=WechatReminders(pg,cfg,clock);service.provider=synthetic_provider(cfg,calls);service.heartbeat()
        assert service.enable(a["id"],eid,a["openid"])["status"]=="ACTIVE"
        # Old confirmed receipt replay on identical backup data uses same service.
        with pg.transaction() as c:
            u=c.execute("SELECT created_at FROM users WHERE id=%s",(a["id"],)).fetchone()
            t=clock.now_utc();receipt="DEL"+t.strftime("%Y%m%d%H%M%S")+"1234ABCD"
            event=recovery.Event(event_id=uuid4(),action="DELETE_OWN",user_id=a["id"],user_created_at=u["created_at"],confirmed_at=t+timedelta(seconds=1),deletion_receipt=receipt)
            doc=recovery.Manifest(version=1,scope="hope-privacy-recovery",backup_id="fixture",backup_at=t,through=event.confirmed_at,realm=cfg.realm_key,events=[event])
            with c.transaction(force_rollback=True):
                recovery.replay(c,doc,"a"*64,backup_id="fixture",preview=False)
                assert c.execute("SELECT status FROM wechat_unlock_reminders").fetchone()["status"]=="CANCELLED"
        assert ex.delete_own_private_content(pg,clock,user_id=a["id"],impact_acknowledged=True)["status"]=="COMPLETED"
        clock.set(datetime(2027,12,24,10,tzinfo=BJ_TZ))
        assert not service.dispatch_one() and calls["sent"]==0
        assert ex.open_experience_items(pg,cipher,clock,user_id=a["id"],experience_id=eid)["received_notes"][0]["body"]=="合成来信"
        with pg.transaction() as c:assert c.execute("SELECT status FROM wechat_unlock_reminders").fetchone()["status"]=="CANCELLED"

@pytest.mark.parametrize("clock_rollback",[False,True])
def test_early_expiry_claim_is_requeued_not_false_success(monkeypatch,clock_rollback):
    from app.hope import worker
    from app.hope.sms import SmsReminderService
    with _setup(START) as (pg,gw,cfg,cipher,clock):
        a=users(pg,cfg,clock,"cleanup-user")[0]
        eid=_buy_paid(pg,gw,cfg,clock,a)["experience_id"]
        seat=ex.list_my_wishes(pg,clock,user_id=a["id"])["items"][0]["my_seat_id"]
        ex.save_wish_draft(pg,cipher,clock,user_id=a["id"],seat_id=seat,wish_text="合成未保存到终态")
        with pg.transaction() as c:
            deadline=c.execute("SELECT write_deadline_at FROM experiences WHERE id=%s",(eid,)).fetchone()["write_deadline_at"]
            key="deadline_cleanup:"+str(eid)
            if not clock_rollback:
                c.execute("UPDATE background_jobs SET run_after=%s WHERE dedupe_key=%s",(clock.now_utc(),key))
        if clock_rollback:
            clock.set(deadline)
            real=worker.claim_due_jobs
            def claim(*args,**kwargs):
                out=real(*args,**kwargs)
                if out and out[0].dedupe_key==key:clock.set(deadline-timedelta(seconds=1))
                return out
            monkeypatch.setattr(worker,"claim_due_jobs",claim)
        svc=SmsReminderService(pg,cipher,cfg,clock)
        run_worker_cycle(pg,gw,svc,cfg,clock,worker_id="fixture",include_sms=False)
        with pg.transaction() as c:
            row=c.execute("SELECT id,status,run_after,attempts FROM background_jobs WHERE dedupe_key=%s",(key,)).fetchone()
            assert row["status"]=="PENDING" and row["run_after"]==deadline and row["attempts"]==0
        monkeypatch.undo();clock.set(deadline)
        run_worker_cycle(pg,gw,svc,cfg,clock,worker_id="fixture",include_sms=False)
        with pg.transaction() as c:
            assert c.execute("SELECT status FROM background_jobs WHERE id=%s",(row["id"],)).fetchone()["status"]=="SUCCEEDED"
            assert c.execute("SELECT status FROM wish_drafts WHERE seat_id=%s",(seat,)).fetchone()["status"]=="EXPIRED_PURGED"

@pytest.mark.parametrize("which",["template","following"])
def test_preflight_rejected_twice_is_bounded_and_does_not_send(setup,which):
    state,client,clock,path=setup
    service=state.wechat_reminders
    old=synthetic_provider(state.hope_cfg,dict(tokens=0,sent=0,following=1,approved=True))
    template={k:old.profile[k] for k in ("template_id","title","content")}
    tokens=[];rejected=[];expire=False
    def endpoint(req):
        p=req.url.path
        if p.endswith("/stable_token"):
            tokens.append("fixture-token-"+str(len(tokens)))
            return httpx.Response(200,json={"access_token":tokens[-1],"expires_in":7200})
        key="template" if p.endswith("/get_all_private_template") else "following" if p.endswith("/user/info") else "send"
        assert key!="send"
        if expire and key==which:
            rejected.append(req.url.params["access_token"])
            return httpx.Response(200,json={"errcode":40014})
        return httpx.Response(200,json={"template_list":[template]} if key=="template" else {"openid":"fixture-owner","subscribe":1})
    service.provider=TemplateProvider(old.cfg,old.profile,transport=httpx.MockTransport(endpoint))
    service.heartbeat();assert client.post(path,json=choice).status_code==200
    expire=True;clock.set(datetime(2027,12,24,23,59,tzinfo=BJ_TZ))
    service.provider.template_expires=service.provider.template_retry=0
    assert not service.dispatch_one()
    assert rejected==tokens and len(rejected)==2


def test_upgrade_repairs_only_proved_legacy_grants_and_false_cleanup_success():
    from pathlib import Path
    with _setup(START) as (pg,gw,cfg,cipher,clock):
        cfg=replace(cfg,ai_day_attempt_budget=1000)
        pg.settings=cfg
        a,b=users(pg,cfg,clock,"previous-owner","other-owner")
        legacy=[_buy_legacy_experience(pg,gw,cfg,clock,a,intent=f"historic-grant-{i}")["experience_id"] for i in range(3)]
        unrelated=_buy_legacy_experience(pg,gw,cfg,clock,b,intent="untouched-grant")["experience_id"]
        proof=ex.delete_own_private_content(pg,clock,user_id=a["id"],impact_acknowledged=True)
        t=clock.now_utc()
        assert proof["status"]=="COMPLETED"
        with pg.transaction() as c:
            # Reconstruct states retained by the old version: one provably
            # earlier authorization, one later re-consent, one in-flight,
            # and an unrelated recipient's grant.
            for eid,uid,consent,status in (
                 (legacy[0],a["id"],t-timedelta(minutes=1),"ACTIVE"),
                 (legacy[1],a["id"],t+timedelta(minutes=1),"ACTIVE"),
                 (legacy[2],a["id"],t-timedelta(minutes=1),"SENDING"),
                 (unrelated,b["id"],t-timedelta(minutes=1),"ACTIVE")):
                c.execute("""INSERT INTO wechat_unlock_reminders(user_id,experience_id,unlock_date,profile,consent_at,
                     updated_at,status,started_at) SELECT %s,id,unlock_date,%s,%s,%s,%s,%s FROM experiences WHERE id=%s""",
                     (uid,"a"*64,consent,consent,status,consent if status=="SENDING" else None,eid))
        cutoff=clock.now_utc()
        c_user,d_user=users(pg,cfg,clock,"expiry-owner","completed-owner")
        eid=_buy_paid(pg,gw,cfg,clock,c_user,intent="early").get("experience_id")
        clean=_buy_paid(pg,gw,cfg,clock,d_user,intent="real-clean").get("experience_id")
        with pg.transaction() as c:
            seat=c.execute("SELECT id FROM seats WHERE experience_id=%s AND role='BUYER'",(eid,)).fetchone()["id"]
            clean_deadline=c.execute("SELECT write_deadline_at FROM experiences WHERE id=%s",(clean,)).fetchone()["write_deadline_at"]
        ex.save_wish_draft(pg,cipher,clock,user_id=c_user["id"],seat_id=seat,wish_text="合成过早结束")
        clock.set(clean_deadline)
        ex.cleanup_expired_experience(pg,clock,experience_id=clean)
        keys=["deadline_cleanup:"+str(x) for x in (eid,clean)]
        migrate=(Path(__file__).resolve().parents[1]/"migrations/0048_repair_retired_legacy_work.sql").read_text()
        with pg.transaction() as c:
            c.execute("UPDATE background_jobs SET status='SUCCEEDED',updated_at=%s,attempts=1 WHERE dedupe_key=ANY(%s)",(cutoff,keys))
            for _ in range(2):
                c.execute(migrate)
                state=c.execute("SELECT experience_id,status FROM wechat_unlock_reminders ORDER BY experience_id").fetchall()
                assert {x["experience_id"]:x["status"] for x in state}==dict(zip(legacy+[unrelated],["CANCELLED","ACTIVE","SENDING","ACTIVE"]))
                assert c.execute("SELECT count(*) n FROM wechat_reminder_receipts WHERE status='CANCELLED'").fetchone()["n"]==1
                rows=c.execute("SELECT dedupe_key,status,run_after,attempts FROM background_jobs WHERE dedupe_key=ANY(%s) ORDER BY id",(keys,)).fetchall()
                assert [(x["status"],x["attempts"]) for x in rows]==[("PENDING",0),("SUCCEEDED",1)]
                assert rows[0]["run_after"]==clean_deadline
