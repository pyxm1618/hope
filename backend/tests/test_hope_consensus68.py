"""Limited consensus regression: isolated database, fake channels, no external calls."""
from datetime import datetime, timedelta, timezone
from io import StringIO
import logging

import pytest
from fastapi import HTTPException
from app.hope.clock import is_within_write_window
from app.hope.ai_guide import AIGuideService, MockAIGuideProvider, AIProviderError
from app.hope.experiences import get_or_init_draft, save_wish_draft
from app.hope.profit_sharing import (submit_after_sales_appeal, review_appeal_and_decide,
    execute_refund_job,resume_original_refund)
from app.hope.orders import confirm_payment_from_wx_payload
from app.hope.jobs import claim_due_jobs
from app.wechat_pay import PayResult
from app.log_sanitize import _SecretRedactingFilter, _RedactingRootFormatter
from test_hope_final_checkout import fixture  # noqa: F401
from test_hope_review_regressions import _wx_paid


def paid(f):
    pg,gw,cfg,clock,b,create=f
    order=create()
    confirmed=confirm_payment_from_wx_payload(pg,cfg,clock,resource=_wx_paid(order,cfg,b["openid"],clock.now_bj()))
    return order, confirmed["experience_id"]


@pytest.mark.parametrize("delta,accepted", [(-61,False),(-60,True),(0,True),(86399,True),(86400,False)])
def test_first_confirmation_skew_and_original_deadline(delta,accepted):
    p=datetime(2026,12,22,16,0,tzinfo=timezone.utc)
    assert is_within_write_window(p,p+timedelta(seconds=delta)) is accepted


def test_actual_log_pipeline_redacts_nested_mixed_case_and_keeps_safe_event():
    stream=StringIO();handler=logging.StreamHandler(stream)
    handler.addFilter(_SecretRedactingFilter());handler.setFormatter(_RedactingRootFormatter())
    logger=logging.getLogger("test.synthetic.consensus");logger.addHandler(handler)
    try:
        logger.warning("probe event %s %s %s",{"nested":[{"ApIv3_KeY":"DEMO_VALUE"}]},
                       "/path?ACCESS_TOKEN=DEMO_VALUE&stable=action","Bearer DEMO_VALUE")
        text=stream.getvalue()
        assert "DEMO_VALUE" not in text and "probe event" in text and "stable=action" in text
    finally: logger.removeHandler(handler)


@pytest.mark.parametrize('refusal',['explicit','unknown','changed'])
def test_original_channel_refund_recovery_authorization_and_no_duplicate(fixture,monkeypatch,refusal):
    pg,gw,cfg,clock,b,_=fixture
    order,_=paid(fixture);no=order["out_trade_no"]
    ap=submit_after_sales_appeal(pg,clock,order_out_trade_no=no,appellant_user_id=b["id"],
        reason_code='REFUND',reason_detail='仅限合成测试退款')
    ref=review_appeal_and_decide(pg,gw,cfg,clock,appeal_no=ap['appeal_no'],reviewer_id='offline',
        decision='APPROVE_REFUND',approved_refund_fen=300)['refund']['out_refund_no']
    requests=[];fake=gw.create_refund
    def initial(**kw):
        requests.append(kw)
        return PayResult(500,'',{'code':'SYSTEM_ERROR'}) if refusal=='unknown' else PayResult(403,'',{'code':'NOT_ENOUGH'})
    monkeypatch.setattr(gw,"create_refund",initial)
    def run():
        job=claim_due_jobs(pg,job_types=['REFUND_EXECUTE'],worker_id='mock-a',clock=clock)[0]
        return execute_refund_job(pg,gw,clock,job,cfg=cfg)['outcome']
    r=run()
    if refusal=='unknown':
        assert r=='RETRY'
        with pytest.raises(HTTPException):
            resume_original_refund(pg,gw,cfg,clock,out_refund_no=ref,operator_id='ops')
        clock.advance(seconds=300);assert run()=='RETRY'
        assert len(requests)==1
        return
    assert r=='REJECTED_AWAITING_ORIGINAL_REVIEW'
    if refusal=='changed':
        with pg.transaction() as c:
            c.execute("UPDATE refunds SET requested_fen=requested_fen+1 WHERE out_refund_no=%s",(ref,))
        with pytest.raises(HTTPException):
            resume_original_refund(pg,gw,cfg,clock,out_refund_no=ref,operator_id='ops')
        assert len(requests)==1
        return
    assert resume_original_refund(pg,gw,cfg,clock,out_refund_no=ref,operator_id='ops')['outcome']=='QUEUED_ORIGINAL_REFUND'
    assert resume_original_refund(pg,gw,cfg,clock,out_refund_no=ref,operator_id='ops')['outcome']=='ALREADY_QUEUED_ORIGINAL_REFUND'
    def accepted(**kw):
        requests.append(kw);return fake(**kw)
    monkeypatch.setattr(gw,'create_refund',accepted)
    assert run()=='PROCESSING' and requests[0]==requests[1]
    clock.advance(seconds=300);assert run()=='SUCCESS' and len(requests)==2
    with pg.transaction() as c:
        assert c.execute('SELECT count(*) n FROM refunds').fetchone()['n']==1


@pytest.mark.parametrize('variant',['same','changed','revised'])
def test_ai_resume_requires_identical_input_step_and_unchanged_draft(fixture,monkeypatch,variant):
    pg,_,cfg,clock,b,_=fixture
    _,exp=paid(fixture)
    with pg.transaction() as c:
        seat=c.execute("SELECT id FROM seats WHERE role='BUYER' AND experience_id=%s",(exp,)).fetchone()['id']
    cipher=cfg.build_cipher();draft=get_or_init_draft(pg,cipher,clock,user_id=b['id'],seat_id=seat)
    provider=MockAIGuideProvider();svc=AIGuideService(pg,cipher,cfg,clock,provider=provider)
    original=provider.next_step
    def fail(**kw): raise AIProviderError('TEST_UNAVAILABLE','离线模拟',retryable=False)
    monkeypatch.setattr(provider,'next_step',fail)
    args=dict(user_id=b['id'],seat_id=seat,request_id='sample',user_input='新的一年想和家人度过更多时光',
              observed_draft_version=draft['draft_version'],observed_step=0)
    first=svc.submit_turn(**args)
    assert first['ok'] is False if 'ok' in first else 'error_code' in first
    monkeypatch.setattr(provider,'next_step',original)
    if variant=='changed': args['user_input']='不同的输入'
    if variant=='revised': save_wish_draft(pg,cipher,clock,user_id=b['id'],seat_id=seat,wish_text='另一次独立手动修改')
    if variant!='same':
        with pytest.raises(HTTPException) as error: svc.submit_turn(**args)
        assert error.value.status_code==409
        return
    res=svc.submit_turn(**args);assert res.get('error_code') is None
    assert svc.submit_turn(**args)['idempotent'] is True
    with pg.transaction() as c:
        assert c.execute("SELECT count(*) AS n FROM ai_turns WHERE request_id='u:sample'").fetchone()['n']==1


def test_buyer_quota_does_not_block_accepted_intent_or_permanently_block_new_purchase(fixture):
    pg,gw,cfg,clock,user,create=fixture
    object.__setattr__(cfg,'buyer_open_order_limit',1)
    object.__setattr__(cfg,'buyer_ten_minute_order_limit',1)
    original=create('first-intent')
    with pytest.raises(HTTPException) as rejected:
        create('different-intent')
    assert rejected.value.status_code==429
    assert create('first-intent')['out_trade_no']==original['out_trade_no']
    confirm_payment_from_wx_payload(pg,cfg,clock,resource=_wx_paid(original,cfg,user['openid'],clock.now_bj()))
    with pytest.raises(HTTPException) as recent: create('different-intent')
    assert recent.value.status_code==429
    clock.advance(seconds=601)
    assert create('different-intent')['out_trade_no']!=original['out_trade_no']


def test_colliding_experience_and_ticket_numbers_retry_without_duplicate_seats_or_wishes(fixture,monkeypatch):
    from app.hope import experiences,orders
    pg,gw,cfg,clock,user,create=fixture
    first,first_exp=paid(fixture)
    second=create('second-order')
    with pg.transaction() as c:
        old_exp=c.execute('SELECT experience_no FROM experiences WHERE id=%s',(first_exp,)).fetchone()['experience_no']
    exp_ids=iter([old_exp,'EXP-NEW-ONLY-ONCE'])
    monkeypatch.setattr(orders,'_gen_experience_no',lambda _:next(exp_ids))
    result=confirm_payment_from_wx_payload(pg,cfg,clock,resource=_wx_paid(second,cfg,user['openid'],clock.now_bj()))
    assert result['experience_id']!=first_exp
    tickets=iter(['TICKET-FIRST','TICKET-FIRST','TICKET-SECOND'])
    monkeypatch.setattr(experiences,'_gen_ticket_no',lambda _:next(tickets))
    for exp in (first_exp,result['experience_id']):
        with pg.transaction() as c: seat=c.execute("SELECT id FROM seats WHERE experience_id=%s AND role='BUYER'",(exp,)).fetchone()['id']
        args=dict(seat_id=seat,user_id=user['id'])
        d=get_or_init_draft(pg,cfg.build_cipher(),clock,**args)
        saved=save_wish_draft(pg,cfg.build_cipher(),clock,expected_draft_version=d['draft_version'],
            wish_text='新一年和好朋友多见两次',**args)
        experiences.confirm_seal_wish(pg,cfg.build_cipher(),clock,expected_draft_version=saved['draft_version'],
            confirmed_explicitly=True,**args)
    with pg.transaction() as c:
        assert c.execute('SELECT count(*) AS n FROM seats').fetchone()['n']==4
        assert [r['ticket_no'] for r in c.execute('SELECT ticket_no FROM sealed_wishes ORDER BY id')]==['TICKET-FIRST','TICKET-SECOND']


def test_early_deadline_cleanup_schedules_original_job_until_actual_deadline(fixture):
    from app.hope.worker import run_worker_cycle
    pg,gw,cfg,clock,user,create=fixture
    _,exp=paid(fixture)
    kind='EXPERIENCE_DEADLINE_CLEANUP'
    with pg.transaction() as c:
        job=c.execute('SELECT id,run_after FROM background_jobs WHERE job_type=%s',(kind,)).fetchone()
        c.execute('UPDATE background_jobs SET run_after=%s WHERE id=%s',(clock.now_utc(),job['id']))
    result=run_worker_cycle(pg,gw,None,cfg,clock,worker_id='local-test',limit=1,include_sms=False)
    assert result['jobs'][0]['result']['deferred_until']==job['run_after']
    with pg.transaction() as c:
        once=c.execute("SELECT id,run_after,attempts,status,lease_owner FROM background_jobs WHERE job_type=%s",(kind,)).fetchall()
        assert once==[dict(job,attempts=0,status='PENDING',lease_owner='')]
    clock.advance(seconds=24*3600+1)
    run_worker_cycle(pg,gw,None,cfg,clock,worker_id='local-test',limit=5,include_sms=False)
    with pg.transaction() as c:
        assert c.execute('SELECT status FROM background_jobs WHERE id=%s',(job['id'],)).fetchone()['status']=='SUCCEEDED'


def test_worker_transient_db_failure_recovers_but_never_swallows_permanent_error(monkeypatch,caplog):
    import psycopg
    from app.hope import worker
    from threading import Event
    class Stop(Event):
        def __init__(self):super().__init__();self.delays=[]
        def wait(self,time=0):self.delays.append(time)
    class Sms:
        def dispatch_due_reminders(self,**kw): return 0
    for mode in ('recover','persist','bad-config'):
        stop=Stop();attempt=[]
        def run(*args,**kwargs):
            attempt.append(1)
            if mode=='bad-config': raise psycopg.errors.InvalidPassword('synthetic fixture')
            if mode=='recover' and len(attempt)==3:stop.set();return {'jobs':[1]}
            raise psycopg.errors.ConnectionFailure('synthetic fixture')
        monkeypatch.setattr(worker,'run_worker_cycle',run)
        with caplog.at_level(logging.INFO):
            if mode=='recover':
                worker.run_background_lanes(None,None,Sms(),None,None,worker_id='isolated',stop=stop)
                assert stop.delays==[1,2] and 'WORKER_DB_RECOVERED' in caplog.text
            else:
                with pytest.raises(psycopg.OperationalError):
                    worker.run_background_lanes(None,None,Sms(),None,None,worker_id='isolated',stop=stop)
                assert len(attempt)==(8 if mode=='persist' else 1)
                assert stop.delays==([1,2,4,8,16,30,30] if mode=='persist' else [])
