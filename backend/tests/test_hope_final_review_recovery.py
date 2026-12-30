"""Synthetic real HTTP and PG. No sends, payment, or live restore."""
from datetime import datetime,timedelta
from uuid import uuid4
from contextlib import closing
import pytest
from fastapi.testclient import TestClient

from app.hope.clock import BJ_TZ
from app.hope.bill_jobs import run_operational_alert_scan
from tests.test_hope_wechat_reminder import setup,choice,synthetic_provider
from tests.test_hope_wechat_once import attach,begin,back,read
from tests.test_hope_m5_http_e2e import _enter,_csrf
from tests.test_hope_m4_ai_sms_ops import _buy_paid
from tests.pg_test_helper import seal_test_buyer
from scripts import replay_privacy_recovery as recovery


def _admin(client,cfg):
    h={'Origin':cfg.public_base_url}
    out=client.post('/api/hope/admin/login',json={'password':cfg.admin_password},headers=h)
    h['X-CSRF-Token']=out.json()['csrf_token']
    return h

def test_scoped_deletion_resolves_only_one_purchase_with_signed_recovery(setup):
    state,client,clock,path=setup;pg=state.hope_pg;cfg=state.hope_cfg
    eid=int(path.split('/')[4])
    with pg.transaction() as c:
        buyer=c.execute('select id,openid,created_at from users').fetchone();created=c.execute('select created_at from experiences where id=%s',(eid,)).fetchone()['created_at']
    eid2=_buy_paid(pg,state.hope_pay_gw,cfg,clock,buyer,intent='other-intent',historical=True)['experience_id']
    seal_test_buyer(pg,cfg,clock,buyer['id'],eid2)
    target=f'/api/hope/experiences/{eid}/privacy-request'
    with closing(TestClient(client.app,base_url=cfg.public_base_url)) as other:
        ses=_enter(other,'/h5','private-other');other.headers.update(_csrf(ses))
        assert other.get(target).status_code in (403,404)
    request=client.post('/api/hope/privacy/delete-mine',json={'experience_id':eid,'impact_acknowledged':True}).json()
    assert request['status']=='PENDING' and client.get(target).json()['request_no']==request['request_no']
    dest='/api/hope/admin/privacy-requests/'+request['request_no']+'/complete'
    with closing(TestClient(client.app,base_url=cfg.public_base_url)) as admin:
        ah=_admin(admin,cfg);clock.advance(minutes=1)
        assert admin.post(dest,json={'impact_reviewed':False},headers=ah).status_code==422
        # Replay the exact same pending signed scope on a rolled-back clone
        # transaction: the ordinary administrative request remains pending.
        with pg.transaction() as c:
            now=clock.now_utc()
            e=recovery.Event(event_id=uuid4(),action='DELETE_EXPERIENCE',user_id=buyer['id'],user_created_at=buyer['created_at'],target_id=eid,target_created_at=created,
                request_created_at=created,deletion_receipt=request['request_no'],confirmed_at=now)
            doc=recovery.Manifest(version=1,scope='hope-privacy-recovery',backup_id='synthetic1',backup_at=created,through=now,realm=cfg.realm_key,events=[e])
            assert recovery.replay(c,doc,'x'*64,backup_id='synthetic1',preview=True)['applied']==1
            with c.transaction(force_rollback=True):
                c.execute("""UPDATE seats SET buyer_private_memo_encrypted='synthetic-new-content',updated_at=%s
                    WHERE experience_id=%s AND role='COMPANION'""",(now+timedelta(minutes=1),eid))
                with pytest.raises(recovery.Refusal):
                    recovery.replay(c,doc,'x'*64,backup_id='synthetic1',preview=False)
                assert c.execute("SELECT buyer_private_memo_encrypted FROM seats WHERE experience_id=%s AND role='COMPANION'",(eid,)).fetchone()['buyer_private_memo_encrypted']=='synthetic-new-content'
        for _ in range(2):
            result=admin.post(dest,json={'impact_reviewed':True},headers=ah)
            assert result.status_code==200,result.text
        assert client.get(target).json()['status']=='COMPLETED'
    with pg.transaction() as c:
        assert [(r['experience_id'],r['deleted_by_owner']) for r in c.execute('select experience_id,deleted_by_owner from sealed_wishes order by experience_id')]==[(eid,True),(eid2,False)]
        assert c.execute('select count(*) n from orders where pay_status=\'PAID\'').fetchone()['n']==2

def test_invite_report_requires_real_visible_card_and_admin_disposition(setup):
    state,owner,clock,path=setup;cfg=state.hope_cfg;pg=state.hope_pg
    with pg.transaction() as c:s=c.execute("select id,version from seats where role='COMPANION'").fetchone()
    inv=owner.post('/api/hope/seats/'+str(s['id'])+'/invite',json=dict(expected_seat_version=s['version'],sender_display_name='测试',recipient_label='朋友',attached_note_body='合成祝福',confirmed_explicitly=True)).json()
    with closing(TestClient(owner.app,base_url=cfg.public_base_url)) as recipient,closing(TestClient(owner.app,base_url=cfg.public_base_url)) as admin:
        ses=_enter(recipient,'/h5','other-guest');recipient.headers.update(_csrf(ses))
        target=dict(target_type='INVITE_CARD',target_id=inv['invite_id'],reason='异常邀请')
        assert recipient.post('/api/hope/reports',json=target).status_code==404
        ctx=dict(target,context_token=inv['token'])
        assert owner.post('/api/hope/reports',json=ctx).status_code==404
        report=recipient.post('/api/hope/reports',json=ctx).json()
        assert report['status']=='OPEN' and report==recipient.post('/api/hope/reports',json=ctx).json()
        ah=_admin(admin,cfg)
        q=admin.get('/api/hope/admin/content-reports',headers=ah).json()['items'][0]
        assert q['target_type']=='INVITE_CARD' and q['target_id']==inv['invite_id'] and not {'body','token','openid','context_token'}&set(q)
        out=admin.post('/api/hope/admin/content-reports/'+str(report['report_id'])+'/disposition',json={'status':'RESOLVED','decision_note':'已核对邀请资料'},headers=ah)
        assert out.status_code==200 and out.json()['status']=='RESOLVED'

@pytest.mark.parametrize("mode",["ordinary","once"])
def test_channel_replay_key_and_unproven_consent_stays_off(setup,mode):
    state,client,clock,path=setup;pg=state.hope_pg;cfg=state.hope_cfg
    if mode=='once':
        service=attach(state,{});assert read(client,back(client,begin(client,path)))=='CONFIRMED'
    else:
        service=state.wechat_reminders; service.provider=synthetic_provider(cfg,dict(following=1,tokens=0,sent=0,approved=True))
        service.heartbeat();assert client.post(path,json=choice).status_code==200
    with pg.transaction() as c:
        wx=c.execute('select * from wechat_unlock_reminders').fetchone()
        u=c.execute('select created_at from users where id=%s',(wx['user_id'],)).fetchone()
        x=c.execute('select created_at from experiences where id=%s',(wx['experience_id'],)).fetchone()
    t=clock.now_utc();clock.advance(seconds=5)
    # Old backup contains ACTIVE; only a signed generation-matched receipt
    # may materialize an outcome, all other restored consents stay stopped.
    event=recovery.Event(event_id=uuid4(),confirmed_at=clock.now_utc(),action='WECHAT_STOP',user_id=wx['user_id'],
      user_created_at=u['created_at'],target_id=wx['experience_id'],target_created_at=x['created_at'],wx_grant=wx['authorization_instance'],
      wx_consent=wx['consent_at'],wx_profile=wx['profile'],wx_scene=wx['scene'],wx_result='ACCEPTED',wx_msgid='fixture-receipt' if mode=='ordinary' else None)
    doc=recovery.Manifest(version=1,scope='hope-privacy-recovery',backup_id='fixture',backup_at=t,through=clock.now_utc(),realm=cfg.realm_key,events=[event])
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    key=Ed25519PrivateKey.generate()
    from cryptography.hazmat.primitives.serialization import Encoding,PublicFormat
    raw=doc.model_dump_json().encode()
    assert recovery.positive_manifest(raw,key.sign(raw),key.public_key().public_bytes(Encoding.PEM,PublicFormat.SubjectPublicKeyInfo))==doc
    with pg.transaction() as c:
        with c.transaction(force_rollback=True):
            recovery.replay(c,doc.model_copy(update={'events':[]}),'y'*64,backup_id='fixture',preview=False)
            assert c.execute('select status from wechat_unlock_reminders').fetchone()['status']=='CANCELLED'
        for i in [0,1]:
            assert recovery.replay(c,doc,'a'*64,backup_id='fixture',preview=False)['already_applied']==i
        assert c.execute('select status from wechat_unlock_reminders').fetchone()['status']=='ACCEPTED'
        assert c.execute('select count(*) n from wechat_reminder_receipts').fetchone()['n']==1
    assert not service.dispatch_one()

def test_once_retry_and_expiry_review_queue(setup):
    state,client,clock,path=setup;pg=state.hope_pg;calls={'reply':{'errcode':42001}}; service=attach(state,calls)
    assert read(client,back(client,begin(client,path)))=='CONFIRMED'
    clock.set(datetime(2027,12,24,23,0,tzinfo=BJ_TZ))
    cfg=service.provider.cfg
    assert run_operational_alert_scan(pg,cfg,clock)['observed']>=2
    assert service.dispatch_one()
    with pg.transaction() as c:assert c.execute('select token_retries,status from wechat_unlock_reminders').fetchone()==dict(token_retries=1,status='ACTIVE')
    clock.advance(seconds=10);calls['reply']={'errcode':0,'errmsg':'ok'}
    assert service.dispatch_one() and not service.dispatch_one()
    assert len(calls['sent'])==2
    with pg.transaction() as c:assert c.execute('select status from wechat_unlock_reminders').fetchone()['status']=='ACCEPTED'

def test_expiry_repair_never_reschedules_money_job(setup):
    state,client,clock,path=setup;pg=state.hope_pg;eid=int(path.split('/')[4]);clock.advance(days=30)
    with pg.transaction() as c:
        c.execute("update background_jobs set attempts=max_attempts,status='FAILED' where dedupe_key=%s",('deadline_cleanup:'+str(eid),))
    assert run_operational_alert_scan(pg,state.hope_cfg,clock)['observed']>=1
    with closing(TestClient(client.app,base_url=state.hope_cfg.public_base_url)) as admin:
        h=_admin(admin,state.hope_cfg);url=f'/api/hope/admin/experiences/{eid}/retry-expiry-cleanup'
        assert admin.post(url,headers=h).json()=={'status':'PENDING','requeued':True}
        assert admin.post(url,headers=h).json()=={'status':'PENDING','requeued':False}
        with pg.transaction() as c:
            j=c.execute("select status,attempts from background_jobs where dedupe_key=%s",('deadline_cleanup:'+str(eid),)).fetchone()
            assert j=={'status':'PENDING','attempts':0}
def test_cleanup_outage_does_not_starve_other_work(monkeypatch):
    import psycopg
    from threading import Event
    from types import SimpleNamespace
    from app.hope import worker
    stop=Event()
    counters={'cleanup':0,'jobs':0}
    def cleanup():
        counters['cleanup']+=1
        raise psycopg.OperationalError('synthetic unavailable')
    def cycle(*args,**kwargs):
        counters['jobs']+=1
        if counters['jobs']==3:stop.set()
        return {'jobs':[1]}
    monkeypatch.setattr(worker,'run_worker_cycle',cycle)
    worker.run_background_lanes(None,None,SimpleNamespace(dispatch_due_reminders=lambda **kw:None),None,None,worker_id='fixture',stop=stop,cleanup=cleanup)
    assert counters=={'cleanup':1,'jobs':3}


@pytest.mark.parametrize("mode",["ordinary","once"])
def test_restored_future_can_only_start_a_new_consent_and_unknown_sending_stays_off(setup,mode):
    state,client,clock,path=setup
    pg=state.hope_pg;cfg=state.hope_cfg
    if mode=='once':
        service=attach(state,{})
        def enable():return read(client,back(client,begin(client,path)))=='CONFIRMED'
    else:
        service=state.wechat_reminders;service.provider=synthetic_provider(cfg,dict(following=1,tokens=0,sent=0,approved=True))
        service.heartbeat()
        def enable():return client.post(path,json=choice).status_code==200
    assert enable()
    t=clock.now_utc();clock.advance(seconds=5)
    d=recovery.Manifest(version=1,scope='hope-privacy-recovery',backup_id='fixture',backup_at=t,through=clock.now_utc(),realm=cfg.realm_key,events=[])
    with pg.transaction() as c:
        old=c.execute('select authorization_instance from wechat_unlock_reminders').fetchone()
        recovery.replay(c,d,'y'*64,backup_id='fixture',preview=False)
        assert c.execute('select status from wechat_unlock_reminders').fetchone()['status']=='CANCELLED'
    assert not service.dispatch_one() and enable()
    with pg.transaction() as c:
        new=c.execute('select authorization_instance from wechat_unlock_reminders').fetchone()
        assert new!=old
        c.execute("update wechat_unlock_reminders set status='SENDING',started_at=%s",(clock.now_utc(),))
        recovery.replay(c,d,'y'*64,backup_id='fixture',preview=False)
        assert c.execute('select status from wechat_unlock_reminders').fetchone()['status']=='UNKNOWN'
    assert client.post(path,json=choice).status_code==409
    assert not service.dispatch_one()

def test_disabled_transport_can_still_cancel_without_direct_receipt_writes(setup):
    from psycopg import sql
    state, client, clock, path=setup; pg=state.hope_pg; cfg=state.hope_cfg
    provider=synthetic_provider(cfg,dict(following=1,tokens=0,sent=0,approved=True))
    state.wechat_reminders.provider=provider;state.wechat_reminders.heartbeat()
    assert client.post(path,json=choice).status_code==200
    state.wechat_reminders.provider=None
    with pg.transaction() as c:
      with c.transaction(force_rollback=True):
        role=sql.Identifier("optional_off_"+uuid4().hex[:12])
        sch=sql.Identifier(c.execute("SELECT current_schema() AS s").fetchone()['s'])
        c.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOSUPERUSER").format(role))
        c.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(sch,role))
        c.execute(sql.SQL("GRANT SELECT,UPDATE ON wechat_unlock_reminders TO {}").format(role))
        c.execute(sql.SQL("SET LOCAL ROLE {}").format(role))
        assert not c.execute("""SELECT has_table_privilege('wechat_reminder_receipts','INSERT') p""").fetchone()['p']
        now=clock.now_utc()
        assert c.execute("""UPDATE wechat_unlock_reminders SET status='CANCELLED',cancelled_at=%s,updated_at=%s
                WHERE status='ACTIVE' RETURNING status""",(now,now)).fetchone()['status']=='CANCELLED'
        c.execute("RESET ROLE")
        assert c.execute("SELECT status FROM wechat_reminder_receipts").fetchone()['status']=='CANCELLED'
