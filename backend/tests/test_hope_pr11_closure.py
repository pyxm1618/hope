"""PostgreSQL and upstream responses use isolated synthetic fixtures."""
from dataclasses import replace
from datetime import datetime,timedelta

import httpx
import pytest

from app.hope import experiences as ex
from app.hope.auth import resolve_or_create_user
from app.hope.clock import BJ_TZ
from tests.pg_test_helper import complete_test_erasure, invite_test_friend, seal_test_buyer, seal_test_friend
from app.hope.reporting import project_usage_for_connection
from app.hope.wechat_reminder import TemplateProvider, WechatReminders
from app.hope.worker import run_worker_cycle
from tests.test_hope_m3_experiences import _setup
from tests.test_hope_m4_ai_sms_ops import _buy_paid
from tests.test_hope_wechat_reminder import setup,choice,synthetic_provider
from tests.test_hope_wechat_once import attach,begin,back,read

START=datetime(2026,12,24,20,tzinfo=BJ_TZ)

def users(pg,cfg,clock,*keys):
    with pg.transaction() as c:
        return [resolve_or_create_user(c,cfg,openid=k,now=clock.now_utc()) for k in keys]

def test_empty_seat_counts_protect_small_pending_cohort():
    from app.hope.config import ATTEMPTS_PER_PERSON
    with _setup(START) as (pg,gw,cfg,_,clock):
        cfg=replace(cfg,ai_day_attempt_budget=12 * 2 * ATTEMPTS_PER_PERSON)
        pg.settings=cfg
        for i in range(10):
            a=users(pg,cfg,clock,f'earlier-{i}')[0]
            _buy_paid(pg,gw,cfg,clock,a,intent=f'early-{i}')
        clock.advance(days=31)
        for i in range(12):
            a=users(pg,cfg,clock,f'later-{i}')[0]
            eid=_buy_paid(pg,gw,cfg,clock,a,intent=f'later-{i}')["experience_id"]
            if i<2:
                invite_test_friend(pg,cfg,clock,a["id"],eid)
        with pg.transaction() as c:
            row=project_usage_for_connection(c,clock.now_utc())
            # 22 companion seats are observable from financial orders.
            # Publishing ten available and ten expired would expose two pending invitations.
            assert row["pending_claim"] is None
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

def test_scoped_deletion_keeps_reminder_only_for_remaining_delivered_content():
    with _setup(START) as (pg,gw,cfg,cipher,clock):
        a,b=users(pg,cfg,clock,"fixture-owner","other-author")
        eid=_buy_paid(pg,gw,cfg,clock,b)["experience_id"]
        inv=invite_test_friend(pg,cfg,clock,b["id"],eid,body="合成来信")
        ex.confirm_claim_invite(pg,cipher,clock,token=inv["token"],claimer_user_id=a["id"])
        seal_test_friend(pg,cfg,clock,a["id"],inv)
        other=_buy_paid(pg,gw,cfg,clock,a,intent="individual")["experience_id"]
        seal_test_buyer(pg,cfg,clock,a["id"],other)
        calls=dict(tokens=0,sent=0,following=1,approved=True,reply={"errcode":0,"msgid":123})
        service=WechatReminders(pg,cfg,clock);service.provider=synthetic_provider(cfg,calls);service.heartbeat()
        assert service.enable(a["id"],eid,a["openid"])["status"]=="ACTIVE"
        assert service.enable(a["id"],other,a["openid"])["status"]=="ACTIVE"
        for target in (eid,other):
            complete_test_erasure(pg,clock,a["id"],target)
        with pg.transaction() as c:
            states=c.execute("SELECT experience_id,status FROM wechat_unlock_reminders").fetchall()
            assert {r["experience_id"]:r["status"] for r in states}=={eid:"ACTIVE",other:"CANCELLED"}
        clock.set(datetime(2027,12,24,10,tzinfo=BJ_TZ))
        note=ex.open_experience_items(pg,cipher,clock,user_id=a["id"],experience_id=eid)["received_notes"][0]
        assert ex.read_letter(pg,cipher,clock,user_id=a["id"],experience_id=eid,note_id=note["note_id"])["body"]=="合成来信"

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


def test_upgrade_repairs_only_false_cleanup_success(tmp_path):
    from app.hope.pg import MIGRATIONS_DIR

    # Replay the repair with the original tables and the deadline columns used by the checkout fixture.
    for migration in MIGRATIONS_DIR.glob("*.sql"):
        if migration.name < "0053_" or migration.name in {"0054_claim_deadlines.sql", "0055_gift_only_orders.sql"}:
            (tmp_path / migration.name).symlink_to(migration)
    with _setup(START, migrations_dir=tmp_path) as (pg,gw,cfg,cipher,clock):
        cfg=replace(cfg,ai_day_attempt_budget=1000)
        pg.settings=cfg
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
        migrate=(tmp_path/"0048_repair_retired_legacy_work.sql").read_text()
        with pg.transaction() as c:
            c.execute("UPDATE background_jobs SET status='SUCCEEDED',updated_at=%s,attempts=1 WHERE dedupe_key=ANY(%s)",(cutoff,keys))
            for _ in range(2):
                c.execute(migrate)
                rows=c.execute("SELECT dedupe_key,status,run_after,attempts FROM background_jobs WHERE dedupe_key=ANY(%s) ORDER BY id",(keys,)).fetchall()
                assert [(x["status"],x["attempts"]) for x in rows]==[("PENDING",0),("SUCCEEDED",1)]
                assert rows[0]["run_after"]==clean_deadline
