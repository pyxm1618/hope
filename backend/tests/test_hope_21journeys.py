import pytest
from fastapi import HTTPException
from test_hope_final_checkout import fixture
import test_hope_consensus68 as s
from app.hope import codes_ops as op
from app.wechat_pay import PayResult
from fastapi.testclient import TestClient
from app.hope.router import create_hope_app
from test_hope_last_five import _admin


def staff_action(cfg, gw, clock, path, body):
    app=create_hope_app(cfg, clock=clock, pay_gateway=gw, run_migrations=False)
    with TestClient(app,base_url=cfg.public_base_url) as client:
        assert client.post(path,json=body).status_code in (401,403)
        return client.post(path,headers=_admin(client,cfg),json=body)

def test_refund_authorization_after_spent_query_budget(fixture, monkeypatch):
    pg,gw,cfg,clock,b,_=fixture
    order,_=s.paid(fixture)
    ap=s.submit_after_sales_appeal(pg,clock,order_out_trade_no=order['out_trade_no'],appellant_user_id=b['id'],reason_code='REFUND',reason_detail='合成隔离本地验证')
    ref=s.review_appeal_and_decide(pg,gw,cfg,clock,appeal_no=ap['appeal_no'],reviewer_id='offline',decision="APPROVE_REFUND", refund_basis="CONTRACTUAL", reason="原单售后凭据已核对",approved_refund_fen=300)['refund']['out_refund_no']
    def run():
        jobs=s.claim_due_jobs(pg,job_types=['REFUND_EXECUTE'],worker_id='mock-a',clock=clock)
        return (s.execute_refund_job(pg,gw,clock,jobs[0],cfg=cfg)['outcome'] if jobs else 'NONE')
    calls=[]
    def deny(**kw):
        calls.append(dict(kw))
        return PayResult(403,'',{'code':'NOT_ENOUGH'})
    monkeypatch.setattr(gw,'create_refund',deny)
    assert run()=='REJECTED_AWAITING_ORIGINAL_REVIEW'
    def authorize():return staff_action(cfg,gw,clock,f'/api/hope/admin/refunds/{ref}/resume-original',{}).json()['outcome']
    assert authorize()=='QUEUED_ORIGINAL_REFUND'
    monkeypatch.setattr(gw,'query_refund',lambda **kw: PayResult(503,'',{'code':'SYSTEM_ERROR'}))
    states=[]
    for _ in range(15):
        clock.advance(seconds=1500);state=run();states.append(state)
        if state in ('NONE','UNKNOWN_PENDING_QUERY'):break
    with pg.transaction() as c:
        job=c.execute("SELECT status FROM background_jobs WHERE job_type='REFUND_EXECUTE' AND dedupe_key=%s",('refund:'+ref,)).fetchone()['status']
        flag=c.execute("SELECT rejection_recovery_authorized FROM refunds WHERE out_refund_no=%s",(ref,)).fetchone()['rejection_recovery_authorized']
    result=authorize()
    assert job=='FAILED' and flag and result=='QUEUED_ORIGINAL_REFUND' and len(calls)==1
    # Repeated operator click doesn't enqueue or authorize a different refund.
    assert authorize()=='ALREADY_QUEUED_ORIGINAL_REFUND'
    with pg.transaction() as c:
        c.execute("UPDATE background_jobs SET attempts=max_attempts WHERE dedupe_key=%s",('refund:'+ref,))
    assert authorize()=='QUEUED_ORIGINAL_REFUND'
    monkeypatch.setattr(gw,'query_refund',lambda **kw: PayResult(404,'',{'code':'RESOURCE_NOT_EXISTS'}))
    run()
    assert len(calls)==2 and calls[0]==calls[1]

def test_unknown_registration_preserves_original_and_allows_later_rebind(fixture,monkeypatch):
    pg,gw,cfg,clock,u,_=fixture
    inventory=op.make_batch(pg,clock,request_id='batch-review-001',name='合成批次',location='合成位置',prefix='CS',count=2,actor='offline')
    def issued(item):
        code=item['code'];v=item.get('inventory_version',1)
        d=op.change_code(pg,clock,code=code,version=v,action='deliver',actor='offline',name='合成摊位',delivered_at=clock.now_utc())
        i=op.change_code(pg,clock,code=code,version=d['version'],action='invite',actor='offline')
        short=op.apply(pg,clock,token=i['activation_token'],user_id=u['id'],secret=cfg.app_secret)['short_code']
        return (code,i['version'],short)
    def confirm(x):
        code,v,short=x
        return op.confirm(pg,clock,gw,code=code,version=v,short=short,actor='offline',evidence='offline-review-002',secret=cfg.app_secret)
    x=issued(inventory['items'][0])
    monkeypatch.setattr(gw,'add_profitsharing_receiver',lambda **kw:PayResult(503,'',{}))
    assert confirm(x)['state']=='UNKNOWN'
    with pytest.raises(HTTPException) as err:
        op.change_code(pg,clock,code=x[0],version=x[1],action='revoke',actor='offline',reason='仅隔离数据')
    assert err.value.status_code == 409
    monkeypatch.undo()
    bound=confirm(x)
    assert bound['state']=='BOUND'
    assert staff_action(cfg,gw,clock,f'/api/hope/admin/codes/{x[0]}/revoke',{'version':bound['version'],'reason':'测试登记已核实'}).status_code==200
    new=issued(inventory['items'][1])
    assert confirm(new)['state']=='BOUND'

def test_log_failure_is_nonfatal_and_does_not_fall_back_to_raw_text():
    import logging
    from app.log_sanitize import _SecretRedactingFilter, _RedactingRootFormatter
    rec=logging.makeLogRecord(dict(msg="demo %(phone)d",args={"phone":42},
        capture=("Cookie: SID=SYNTHETIC; X=SYNTHETIC\r\n\tY=SYNTHETIC",{"event":"-----BEGIN PRIVATE KEY-----\nSYNTHETIC\n-----END PRIVATE KEY-----"})))
    assert _SecretRedactingFilter().filter(rec)
    assert rec.getMessage()=="Log details omitted: invalid format"
    assert "SYNTHETIC" not in str(rec.capture)
    raw=_RedactingRootFormatter(logging.Formatter("%(message)s %(capture)s")).format(rec)
    assert "SYNTHETIC" not in raw


def test_stale_worker_keeps_explicit_rejection_as_evidence_without_changing_new_lease(fixture, monkeypatch):
    pg,gw,cfg,clock,b,_=fixture
    order,_=s.paid(fixture)
    ap=s.submit_after_sales_appeal(pg,clock,order_out_trade_no=order['out_trade_no'],appellant_user_id=b['id'],reason_code='REFUND',reason_detail='隔离交接')
    ref=s.review_appeal_and_decide(pg,gw,cfg,clock,appeal_no=ap['appeal_no'],reviewer_id='offline',decision="APPROVE_REFUND", refund_basis="CONTRACTUAL", reason="原单售后凭据已核对",approved_refund_fen=300)['refund']['out_refund_no']
    first=s.claim_due_jobs(pg,job_types=['REFUND_EXECUTE'],worker_id='first',clock=clock)[0]
    second=[]
    def return_after_handoff(**kw):
        clock.advance(seconds=65)
        second.extend(s.claim_due_jobs(pg,job_types=['REFUND_EXECUTE'],worker_id='second',clock=clock))
        return PayResult(403,'',{'code':'NOT_ENOUGH'})
    monkeypatch.setattr(gw,'create_refund',return_after_handoff)
    assert s.execute_refund_job(pg,gw,clock,first,cfg=cfg)['outcome']=='REJECTION_RECORDED_AFTER_HANDOFF'
    with pg.transaction() as c:
        row=c.execute("SELECT rejected_request,rejection_recovery_authorized,status FROM refunds WHERE out_refund_no=%s",(ref,)).fetchone()
        job=c.execute("SELECT lease_version,lease_owner,status FROM background_jobs WHERE id=%s",(first.id,)).fetchone()
    assert row['rejected_request']['refund_fen']==300 and row['rejected_request']['out_refund_no']==ref
    assert not row['rejection_recovery_authorized'] and row['status']=='PROCESSING'
    assert job==dict(lease_owner='second',lease_version=second[0].lease_version,status='RUNNING')
    monkeypatch.setattr(gw,'create_refund',lambda **kw:pytest.fail('an absent order is not evidence to resend'))
    monkeypatch.setattr(gw,'query_refund',lambda **kw:PayResult(404,'',{'code':'RESOURCE_NOT_EXISTS'}))
    assert s.execute_refund_job(pg,gw,clock,second[0],cfg=cfg)['outcome']=='RETRY'


@pytest.mark.parametrize('delivery',['SENT','UNKNOWN','FAILED'])
def test_otp_feedback_and_cooldown_are_independent_of_delivery_receipt(fixture,delivery):
    from app.hope.sms import SmsReminderService,MockSmsProvider,SmsSendResult
    pg,gw,cfg,clock,b,_=fixture
    class Fake(MockSmsProvider):
        calls=0
        def send_verification_code(self,phone,code):
            self.calls+=1
            return SmsSendResult(status=delivery,provider_msg_id='',sanitized_meta='{}')
    fake=Fake();svc=SmsReminderService(pg,cfg.build_cipher(),cfg,clock,provider=fake)
    def send():return svc.request_verification_code(user_id=b['id'],phone='13800000001')
    if delivery=='FAILED':
        with pytest.raises(HTTPException) as e:send()
        assert e.value.status_code==502
    else:
        response=send()
        assert response['delivery_status']==delivery and response['verification_id']
    with pytest.raises(HTTPException) as e:send()
    assert e.value.status_code==429 and fake.calls==1


def test_database_interruption_does_not_consume_processing_budget(fixture,monkeypatch):
    import psycopg
    from app.hope import worker
    from app.hope.jobs import enqueue_job
    pg,gw,cfg,clock,b,create=fixture
    with pg.transaction() as c:
        id_=enqueue_job(c,job_type='REFUND_EXECUTE',dedupe_key='refund:isolated',
                        payload={'refund_id':123},run_after=clock.now_utc(),now=clock.now_utc(),max_attempts=1)
    def interrupt(*args,**kw): raise psycopg.OperationalError('test: transient')
    monkeypatch.setattr(worker,'execute_refund_job',interrupt)
    with pytest.raises(psycopg.OperationalError):
        worker.run_worker_cycle(pg,gw,None,cfg,clock,worker_id='isolated',limit=1,include_sms=False)
    with pg.transaction() as c:
        row=c.execute("SELECT status,attempts,needs_escalation,run_after FROM background_jobs WHERE id=%s",(id_,)).fetchone()
    assert row['status']=='PENDING' and row['attempts']==0 and not row['needs_escalation']
    assert row['run_after']>clock.now_utc()


def test_alerts_and_financial_reason_are_allowlisted():
    import logging
    from app.hope.financial_diagnostics import safe_financial_reason
    from app.hope.http_privacy import SafeHttpFormatter
    assert safe_financial_reason('ORIGINAL_SPLIT_STILL_UNCONFIRMED')=='ORIGINAL_SPLIT_STILL_UNCONFIRMED'
    assert safe_financial_reason('private arbitrary text')=='PROVIDER_ERROR'
    rec=logging.makeLogRecord(dict(name="hope.alerts",msg="LOCAL_ALERT_SCAN_FAILED",args=(),levelno=40))
    assert SafeHttpFormatter().format(rec)=="ERROR alerts.LOCAL_ALERT_SCAN_FAILED"
    rec.msg="SYNTHETIC"
    assert 'SYNTHETIC' not in SafeHttpFormatter().format(rec)

@pytest.mark.parametrize('call,params',[
    ('create_miniprogram_payment',dict(out_trade_no='fixture',description='fixture',amount_fen=300,payer_openid='fixture',profit_sharing=True)),
    ('query_order',dict(out_trade_no='fixture')),('close_order',dict(out_trade_no='fixture')),
    ('add_profitsharing_receiver',dict(openid='fixture'))])
@pytest.mark.parametrize('error,code,retry',[(TimeoutError,503,True),(TypeError,500,False),(None,500,False)])
def test_wechat_legacy_adapters_distinguish_local_and_network_failures(call,params,error,code,retry):
    from types import SimpleNamespace
    from app.wechat_pay import WeChatPayGateway,WeChatPayError
    class Fake:
        def __getattr__(self,key):
            def fail(**kw):
                raise error('fixture-private')
            return fail
    gw=object.__new__(WeChatPayGateway)
    gw.settings=SimpleNamespace(mock_mode=False,notify_url='https://example.invalid/test',wx_channel='h5',wx_appid='test')
    gw._client=Fake() if error else None
    with pytest.raises(WeChatPayError) as e:getattr(gw,call)(**params)
    assert (e.value.status_code,e.value.retryable,e.value.raw_body)==(code,retry,'')
    assert 'fixture-private' not in str(e.value)


def test_quota_uses_after_lock_time_across_expiry_and_ten_minute_boundary(fixture):
    from app.hope.orders import confirm_payment_from_wx_payload
    from concurrent.futures import ThreadPoolExecutor
    from datetime import timedelta
    from time import monotonic,sleep
    pg,gw,cfg,clock,b,create=fixture
    object.__setattr__(cfg,'buyer_open_order_limit',1)
    object.__setattr__(cfg,'buyer_ten_minute_order_limit',1)
    first=create('old')
    with pg.transaction() as c:
        c.execute("UPDATE orders SET order_expires_at=%s WHERE out_trade_no=%s",
                  (clock.now_utc()+timedelta(minutes=10),first['out_trade_no']))
    clock.advance(seconds=599)
    with ThreadPoolExecutor(1) as threads:
        with pg.transaction() as c:
            c.execute('SELECT id FROM users WHERE id=%s FOR UPDATE',(b['id'],))
            future=threads.submit(create,'new')
            cutoff=monotonic()+5
            while monotonic()<cutoff:
                q=c.execute("SELECT EXISTS(SELECT FROM pg_stat_activity WHERE pg_backend_pid()=ANY(pg_blocking_pids(pid))) AS blocked").fetchone()
                if q['blocked']:break
                sleep(.02)
            assert q['blocked'], 'fixture must actually have waited for the borrower lock'
            clock.advance(seconds=2)
            # The channel must confirm closure before a different first purchase.
            closed = confirm_payment_from_wx_payload(pg, cfg, clock, resource={
                "appid": cfg.wx_appid, "mchid": cfg.wxpay_mchid,
                "trade_state": "CLOSED", "out_trade_no": first["out_trade_no"],
            })
            assert closed["pay_status"] == "CLOSED"
        assert future.result(timeout=10)['out_trade_no']!=first['out_trade_no']


def test_unfinished_legacy_turn_without_immutable_intent_preserves_saved_input(fixture,monkeypatch):
    pg,_,cfg,clock,b,_=fixture
    _,exp=s.paid(fixture)
    with pg.transaction() as c:
        seat=c.execute("SELECT id FROM seats WHERE role='BUYER' AND experience_id=%s",(exp,)).fetchone()['id']
    cipher=cfg.build_cipher()
    draft=s.get_or_init_draft(pg,cipher,clock,user_id=b['id'],seat_id=seat)
    provider=s.MockAIGuideProvider()
    svc=s.AIGuideService(pg,cipher,cfg,clock,provider=provider)
    def fail(**kw):raise s.AIProviderError('MODEL_TIMEOUT','隔离模拟',retryable=False)
    monkeypatch.setattr(provider,'next_step',fail)
    args=dict(user_id=b['id'],seat_id=seat,request_id='older',user_input='离线测试原文',
              observed_draft_version=draft['draft_version'],observed_step=0)
    svc.submit_turn(**args)
    with pg.transaction() as c:
        before=c.execute("UPDATE ai_turns SET metadata_encrypted='' WHERE seat_id=%s AND request_id='u:older' RETURNING content_encrypted",(seat,)).fetchone()
    monkeypatch.setattr(provider,'next_step',lambda **kw:pytest.fail('must not guess previous request or consume quota'))
    with pytest.raises(HTTPException) as e:svc.submit_turn(**args)
    assert e.value.status_code==409 and '重新打开草稿' in e.value.detail
    with pg.transaction() as c:
        assert c.execute("SELECT content_encrypted FROM ai_turns WHERE seat_id=%s AND request_id='u:older'",(seat,)).fetchone()==before


def test_reconnect_repairs_interrupted_claim_before_new_work(fixture,monkeypatch):
    import psycopg
    from threading import Event
    from app.hope import worker
    from app.hope.jobs import enqueue_job
    pg,gw,cfg,clock,_,_=fixture
    with pg.transaction() as c:
        job_id=enqueue_job(c,job_type='REFUND_EXECUTE',dedupe_key='refund:recover',payload={'refund_id':1},
            run_after=clock.now_utc(),now=clock.now_utc(),max_attempts=1)
    class Stop(Event):
        def wait(self,t=0): pass
    class SMS:
        def dispatch_due_reminders(self,**kw):return []
    stop=Stop();repairs=[];domain=[]
    def business(*args,**kw):
        domain.append(1);raise psycopg.OperationalError('interrupted')
    monkeypatch.setattr(worker,'execute_refund_job',business)
    original=worker._return_interrupted_job
    def save(pg,job,clock):
        repairs.append(job.lease_version)
        if len(repairs)<3:raise psycopg.OperationalError('temporarily still offline')
        original(pg,job,clock);stop.set()
    monkeypatch.setattr(worker,'_return_interrupted_job',save)
    worker.run_background_lanes(pg,gw,SMS(),cfg,clock,worker_id='test',stop=stop)
    with pg.transaction() as c:
        row=c.execute('SELECT status,attempts FROM background_jobs WHERE id=%s',(job_id,)).fetchone()
    assert row==dict(status='PENDING',attempts=0) and len(set(repairs))==1 and len(repairs)==3 and domain==[1]


def test_authoritative_terminal_receipt_invalidates_pending_refund_grant(fixture,monkeypatch):
    pg,gw,cfg,clock,b,_=fixture
    order,_=s.paid(fixture)
    ap=s.submit_after_sales_appeal(pg,clock,order_out_trade_no=order['out_trade_no'],appellant_user_id=b['id'],reason_code='REFUND',reason_detail='合成复核')
    ref=s.review_appeal_and_decide(pg,gw,cfg,clock,appeal_no=ap['appeal_no'],reviewer_id='fixture',decision="APPROVE_REFUND", refund_basis="CONTRACTUAL", reason="原单售后凭据已核对",approved_refund_fen=300)['refund']['out_refund_no']
    sent=[];original=gw.create_refund
    def declined(**kw):
        sent.append(kw);return PayResult(403,'',{'code':'NOT_ENOUGH'})
    monkeypatch.setattr(gw,'create_refund',declined)
    def job():return s.claim_due_jobs(pg,job_types=['REFUND_EXECUTE'],worker_id='test',clock=clock)[0]
    assert s.execute_refund_job(pg,gw,clock,job(),cfg=cfg)['outcome']=='REJECTED_AWAITING_ORIGINAL_REVIEW'
    path=f'/api/hope/admin/refunds/{ref}/resume-original'
    assert staff_action(cfg,gw,clock,path,{}).json()['outcome']=='QUEUED_ORIGINAL_REFUND'
    # Inject only a subsequent same-order authoritative query reply into the fake.
    receipt=original(**sent[0]).data
    monkeypatch.setattr(gw,'query_refund',lambda **kw:PayResult(200,'',{**receipt,'status':'SUCCESS'}))
    s.execute_refund_job(pg,gw,clock,job(),cfg=cfg)
    with pg.transaction() as c:
        r=c.execute('SELECT status,rejection_recovery_authorized,rejected_request FROM refunds WHERE out_refund_no=%s',(ref,)).fetchone()
    assert r['status']=='SUCCESS' and not r['rejection_recovery_authorized'] and r['rejected_request']['out_refund_no']==ref
    assert staff_action(cfg,gw,clock,path,{}).status_code==409 and len(sent)==1


@pytest.mark.parametrize('legacy_inventory_expires',[False,True])
def test_after_private_invite_expires_only_original_dispatch_can_be_settled(fixture,monkeypatch,legacy_inventory_expires):
    from app.hope.admin import create_promo_batch
    from app.hope.auth import issue_promo_entitlement_for_scan
    pg,gw,cfg,clock,user,_=fixture
    batch=op.make_batch(pg,clock,request_id='original-receipt',name='现场库存',location='测试',prefix='NEW',count=2,actor='offline')
    old=(create_promo_batch(pg,cfg,clock,batch_name='兼容旧库存',prefix='OLD',count=1,expires_in_days=1)[0]['code']
         if legacy_inventory_expires else batch['items'][0]['code'])
    new=batch['items'][1]['code']
    def prepare(code):
        delivered=op.change_code(pg,clock,code=code,version=1,action='deliver',actor='offline',name='现场',delivered_at=clock.now_utc())
        inv=op.change_code(pg,clock,code=code,version=delivered['version'],action='invite',actor='offline')
        orig=op.apply(pg,clock,token=inv['activation_token'],user_id=user['id'],secret=cfg.app_secret)
        return inv,orig['short_code']
    inv,short=prepare(old)
    def new_confirm(code,ver,proof):
        return staff_action(cfg,gw,clock,f'/api/hope/admin/codes/{code}/confirm',
            dict(version=ver,short_code=proof,evidence='fixture-original-meeting'))
    def follow(code,ver,application):
        return staff_action(cfg,gw,clock,f'/api/hope/admin/codes/{code}/recheck-registration',
            dict(version=ver,original_registration_id=application,evidence='fixture-ticket'))
    def status_row(code):
        return op.inventory(pg,clock,batch_id=None,code=code,offset=0,limit=10)[0]
    def appid(code):
        with pg.transaction() as c:
            return c.execute("SELECT a.id FROM code_activation_applications a JOIN code_activation_invites i ON i.id=a.invite_id JOIN promo_codes p ON p.id=i.code_id WHERE p.code=%s",(code,)).fetchone()['id']
    a=appid(old);ver=inv['version'];attempts=[];original=gw.add_profitsharing_receiver
    def maybe(**kw):attempts.append(kw);return PayResult(503,'',{})
    monkeypatch.setattr(gw,'add_profitsharing_receiver',maybe)
    assert follow(old,ver,a).status_code==409 and not attempts   # pending, no prior two-party check
    assert new_confirm(old,ver,short).json()['state']=='UNKNOWN'
    del short
    clock.advance(seconds=(86401 if legacy_inventory_expires else 901))
    with pytest.raises(HTTPException):
        op.apply(pg,clock,token=inv['activation_token'],user_id=user['id'],secret=cfg.app_secret)
    assert status_row(old)['original_registration_id']==a
    assert follow(old,ver,a).json()['state']=='UNKNOWN'
    assert appid(old)==a and len(attempts)==2
    ni,nshort=prepare(new)
    assert follow(new,ni['version'],a).status_code==409
    assert new_confirm(new,ni['version'],nshort).status_code==409 and len(attempts)==2
    monkeypatch.setattr(gw,'add_profitsharing_receiver',lambda **kw: (attempts.append(kw),original(**kw))[1])
    result=follow(old,ver,a).json()
    assert all(x=={'openid':user['openid']} for x in attempts)
    assert result['state']==('VERIFIED_EXPIRED' if legacy_inventory_expires else 'BOUND')
    state=status_row(old)
    assert state['original_registration_id'] is None and state['available'] is (not legacy_inventory_expires)
    if legacy_inventory_expires:
        assert state['status']=='UNBOUND' and not state['ever_bound']
        with pg.transaction() as c:
            qualification=issue_promo_entitlement_for_scan(c,buyer_user_id=user['id'],buyer_openid=user['openid'],promo_code=old,now=clock.now_utc())
            assert not qualification[0]
            ev=c.execute("SELECT actor_type,actor_id,metadata_json FROM audit_events WHERE resource_id=%s AND event_type='CODE_EXPIRED_ORIGINAL_RECEIVER_CONFIRMED'",(old,)).fetchone()
            assert (ev['actor_type'],ev['actor_id'])==('ADMIN','admin')
            assert ev['metadata_json']['verified_registration'] and ev['metadata_json']['application']==a
    assert staff_action(cfg,gw,clock,f'/api/hope/admin/codes/{old}/revoke',dict(version=state['version'],reason='换新码')).status_code==200
    assert new_confirm(new,ni['version'],nshort).json()['state']=='BOUND'


def test_multiline_and_prefixed_text_log_redaction_keeps_no_tail():
    from app.log_sanitize import redact_secrets
    for text in ['{"api_key": "fixture-one\nfixture-two"}','frame Cookie: a=fixture-one; b=fixture-two',
                 "secret='fixture-one\nfixture-two", 'authorization="fixture-one\\"still-fixture-two"']:
        assert 'fixture-' not in redact_secrets(text)
    assert 'public=yes' in redact_secrets('route?api_key=fixture-one&public=yes')
