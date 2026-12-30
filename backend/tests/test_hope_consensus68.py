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


@pytest.mark.parametrize("delta,accepted", [(-61,False),(-60,True),(0,True),(86400,True),(72*3600,True),(30*86400-1,True),(30*86400,False)])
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
        logger.warning("service callback openid=%s attempts=%d","DEMO_VALUE",3)
        assert "openid=*** attempts=3" in stream.getvalue()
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
        decision="APPROVE_REFUND", refund_basis="CONTRACTUAL", reason="原单售后凭据已核对",approved_refund_fen=300)['refund']['out_refund_no']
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
    with pytest.raises(HTTPException) as recent: create('different-intent',gift_only=True)
    assert recent.value.status_code==429
    clock.advance(seconds=601)
    assert create('different-intent',gift_only=True)['out_trade_no']!=original['out_trade_no']


def test_colliding_experience_and_ticket_numbers_retry_without_duplicate_seats_or_wishes(fixture,monkeypatch):
    from app.hope import experiences,orders
    from app.hope.auth import resolve_or_create_user
    pg,gw,cfg,clock,user,create=fixture
    first,first_exp=paid(fixture)
    with pg.transaction() as c:
        other=resolve_or_create_user(c, cfg, openid="collision-second", now=clock.now_utc())
        old_exp=c.execute('SELECT experience_no FROM experiences WHERE id=%s',(first_exp,)).fetchone()['experience_no']
    second=orders.create_order(pg,gw,cfg,clock,buyer_user_id=other["id"],buyer_openid=other["openid"],
        seat_count=2, unlock_date_str=first["unlock_date"], checkout_intent='second-order',
        agreed_after_sales=True,entry_source="ORGANIC")
    exp_ids=iter([old_exp,'EXP-NEW-ONLY-ONCE'])
    monkeypatch.setattr(orders,'_gen_experience_no',lambda _:next(exp_ids))
    result=confirm_payment_from_wx_payload(pg,cfg,clock,resource=_wx_paid(second,cfg,other['openid'],clock.now_bj()))
    assert result['experience_id']!=first_exp
    tickets=iter(['TICKET-FIRST','TICKET-FIRST','TICKET-SECOND'])
    monkeypatch.setattr(experiences,'_gen_ticket_no',lambda _:next(tickets))
    for exp,owner in ((first_exp,user),(result['experience_id'],other)):
        with pg.transaction() as c: seat=c.execute("SELECT id FROM seats WHERE experience_id=%s AND role='BUYER'",(exp,)).fetchone()['id']
        args=dict(seat_id=seat,user_id=owner['id'])
        from tests.pg_test_helper import guide_test_wish
        version=guide_test_wish(pg,cfg,clock,owner['id'],seat)
        saved=save_wish_draft(pg,cfg.build_cipher(),clock,expected_draft_version=version,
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
    assert result['jobs'][0]['result']['deferred_until']==job['run_after'].isoformat()
    with pg.transaction() as c:
        once=c.execute("SELECT id,run_after,attempts,status,lease_owner FROM background_jobs WHERE job_type=%s",(kind,)).fetchall()
        assert once==[dict(job,attempts=0,status='PENDING',lease_owner='')]
    clock.set(job['run_after']+timedelta(seconds=1))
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
    for mode in ('recover','long-outage','bad-config'):
        stop=Stop();attempt=[]
        def run(*args,**kwargs):
            attempt.append(1)
            if mode=='bad-config': raise psycopg.errors.InvalidPassword('synthetic fixture')
            if (mode=='recover' and len(attempt)==3) or (mode=='long-outage' and len(attempt)==12):stop.set();return {'jobs':[1]}
            raise psycopg.errors.ConnectionFailure('synthetic fixture')
        monkeypatch.setattr(worker,'run_worker_cycle',run)
        with caplog.at_level(logging.INFO):
            if mode!='bad-config':
                worker.run_background_lanes(None,None,Sms(),None,None,worker_id='isolated',stop=stop)
                assert stop.delays==([2,4] if mode=='recover' else [2,4,8,16,32]+[60]*6)
                assert 'WORKER_DB_RECOVERED' in caplog.text
            else:
                with pytest.raises(psycopg.OperationalError):
                    worker.run_background_lanes(None,None,Sms(),None,None,worker_id='isolated',stop=stop)
                assert len(attempt)==1
                assert stop.delays==[]


def test_paused_inflight_reconciliation_never_redispatches_on_missing_original(fixture,monkeypatch):
    from app.hope.profit_sharing import execute_profit_share_job
    from test_hope_financial_state import _buyer,_checkout
    pg,gw,cfg,clock,_,_=fixture
    b,token=_buyer(pg,gw,cfg,clock,promo=True)
    order=_checkout(pg,gw,cfg,clock,b,"paused-existing",token)
    confirm_payment_from_wx_payload(pg,cfg,clock,resource=_wx_paid(order,cfg,b["openid"],clock.now_bj()))
    no=order['out_trade_no']
    with pg.transaction() as c:
        orig=c.execute("""UPDATE profit_sharing_intents SET request_dispatched=TRUE,status='PROCESSING',
            first_requested_at=%s WHERE order_id=%s RETURNING out_order_no""",(clock.now_utc(),order['order_id'])).fetchone()['out_order_no']
    appeal=submit_after_sales_appeal(pg,clock,order_out_trade_no=no,appellant_user_id=b['id'],
        reason_code='REFUND',reason_detail='仅限测试核查')
    with pg.transaction() as c:
        c.execute("""UPDATE background_jobs SET status='PAUSED',last_error='OPEN_APPEAL_OR_REFUND_HOLD'
                     WHERE dedupe_key=%s""",('split:'+no,))
    review_appeal_and_decide(pg,gw,cfg,clock,appeal_no=appeal['appeal_no'],reviewer_id='ops',decision='REJECT')
    job=claim_due_jobs(pg,job_types=['PROFIT_SHARE'],worker_id='mock-local',clock=clock)[0]
    refs=[]
    def missing(**kw):
        refs.append(kw['out_order_no']);return PayResult(404,'',{'code':'RESOURCE_NOT_EXISTS'})
    monkeypatch.setattr(gw,'query_profitsharing',missing)
    monkeypatch.setattr(gw,'request_profitsharing',lambda **kw: pytest.fail('no renewed external dispatch authority'))
    monkeypatch.setattr(gw,'query_profitsharing_amounts',lambda **kw: pytest.fail('aggregate balance not evidence for the receiver'))
    execute_profit_share_job(pg,gw,cfg,clock,job)
    assert refs==[orig]
    with pg.transaction() as c:
        assert c.execute('SELECT status FROM profit_sharing_intents WHERE order_id=%s',(order['order_id'],)).fetchone()['status']=='PROCESSING'
        assert c.execute('SELECT count(*) n FROM background_jobs WHERE dedupe_key=%s',('split:'+no,)).fetchone()['n']==1


def test_partial_then_full_refund_cancels_unsent_fixed_commission(fixture):
    from test_hope_financial_state import _buyer,_checkout
    from app.hope.profit_sharing import handle_refund_notify_resource
    pg,gw,cfg,clock,_,_=fixture
    b,token=_buyer(pg,gw,cfg,clock,promo=True)
    order=_checkout(pg,gw,cfg,clock,b,"two-refund-stages",token)
    fact=_wx_paid(order,cfg,b["openid"],clock.now_bj())
    confirm_payment_from_wx_payload(pg,cfg,clock,resource=fact)
    original=order['out_trade_no']
    for i,amount in enumerate((200,order['amount_fen']-200)):
        ap=submit_after_sales_appeal(pg,clock,order_out_trade_no=original,appellant_user_id=b['id'],reason_code='REFUND',reason_detail='分次退款测试')
        ref=review_appeal_and_decide(pg,gw,cfg,clock,appeal_no=ap['appeal_no'],reviewer_id='ops',decision="APPROVE_REFUND", refund_basis="CONTRACTUAL", reason="原单售后凭据已核对",approved_refund_fen=amount)['refund']['out_refund_no']
        r=handle_refund_notify_resource(pg,cfg,clock,resource={'mchid':cfg.wxpay_mchid,'out_trade_no':original,
            'transaction_id':fact['transaction_id'],'out_refund_no':ref,'refund_id':f'mock-approved-{i}','refund_status':'SUCCESS',
            'amount':{'total':order['amount_fen'],'refund':amount}})
        assert r['outcome']=='SUCCESS'
        with pg.transaction() as c:
            intent=c.execute('SELECT status,last_error,request_dispatched FROM profit_sharing_intents WHERE order_id=%s',(order['order_id'],)).fetchone()
            assert (intent['status'],intent['request_dispatched'])==(('MANUAL_REVIEW' if not i else 'CANCELLED'),False)
    with pg.transaction() as c:
        assert c.execute('SELECT sum(actual_refund_fen) n FROM refunds WHERE order_id=%s',(order['order_id'],)).fetchone()['n']==order['amount_fen']


def test_uncertain_original_receiver_is_not_forgotten_or_replaced_when_paused(fixture,monkeypatch):
    from app.hope import codes_ops as ops
    pg,gw,cfg,clock,user,_=fixture
    generated=ops.make_batch(pg,clock,request_id='batch-sample-01',name='合成批次',location='合成位置',prefix='CS',count=1,actor='ops')
    code=generated['items'][0]['code']
    def change(v,action,**kw):return ops.change_code(pg,clock,code=code,version=v,action=action,actor='ops',**kw)
    v=generated['items'][0].get('inventory_version',1)
    d=change(v,'deliver',name='合成摊位',delivered_at=clock.now_utc())
    issued=change(d['version'],'invite')
    token=issued['activation_token']
    short=ops.apply(pg,clock,token=token,user_id=user['id'],secret=cfg.app_secret)['short_code']
    def bind(v):return ops.confirm(pg,clock,gw,code=code,version=v,short=short,actor='ops',evidence='local-evidence-1',secret=cfg.app_secret)
    original=gw.add_profitsharing_receiver
    monkeypatch.setattr(gw,'add_profitsharing_receiver',lambda **kw:PayResult(503,'',{}))
    assert bind(issued['version'])['state']=='UNKNOWN'
    paused=change(issued['version'],'pause',reason='暂停核对')
    clock.advance(seconds=901)
    assert ops.applicant_status(pg,clock,token=token,user_id=user['id'])['state']=='REVIEW'
    resumed=change(paused['version'],'resume',reason='受控核验')
    with pytest.raises(HTTPException): change(resumed['version'],'invite')
    monkeypatch.setattr(gw,'add_profitsharing_receiver',original)
    assert bind(resumed['version'])['state']=='BOUND'
    with pg.transaction() as c:
        assert c.execute('SELECT distributor_openid FROM promo_codes WHERE code=%s',(code,)).fetchone()['distributor_openid']==user['openid']


def test_j_checkout_crosses_midnight_reuses_same_intent_and_reenables_primary(tmp_path):
    from threading import Thread
    from time import sleep,monotonic
    from test_hope_h5_browser_smoke import local_browser_server
    with local_browser_server() as (clock,run):
        now=clock.now_bj()
        clock.advance(seconds=(now.replace(hour=23,minute=59,second=59,microsecond=0)-now).total_seconds())
        signal=tmp_path/'quote'
        def next_day():
            until=monotonic()+20
            while not (tmp_path/'quote.ready').exists() and monotonic()<until:sleep(.02)
            if (tmp_path/'quote.ready').exists():
                clock.advance(seconds=3);(tmp_path/'quote.advanced').touch()
        helper=Thread(target=next_day,daemon=True);helper.start()
        try:run('hope_consensus_checkout.cjs',HOPE_QUOTE_SIGNAL=str(signal))
        finally:helper.join(timeout=1)
        with run.app.state.hope_pg.transaction() as c:
            rows=c.execute("SELECT pay_status FROM orders").fetchall()
            assert rows==[{'pay_status':'PAID'}]


@pytest.mark.parametrize("exception,code,retry",[(TimeoutError,503,True),(TypeError,500,False),(ValueError,502,False)])
def test_payment_query_distinguishes_transport_local_and_unconfirmed_without_retry_authority(exception,code,retry):
    from app.wechat_pay import WeChatPayGateway,WeChatPayError
    from types import SimpleNamespace
    def fail(**kwargs):
        raise exception("synthetic-private-marker")
    gateway=object.__new__(WeChatPayGateway)
    gateway.settings=SimpleNamespace(mock_mode=False)
    gateway._client=SimpleNamespace(profitsharing_amount_query=fail)
    with pytest.raises(WeChatPayError) as caught:gateway.query_profitsharing_amounts(transaction_id="original-synthetic")
    assert (caught.value.status_code,caught.value.retryable,caught.value.raw_body)==(code,retry,"")
    assert "synthetic-private-marker" not in str(caught.value)


def test_failed_close_followup_keeps_order_locked_and_records_each_operator_action():
    from fastapi.testclient import TestClient
    from app.hope.router import create_hope_app
    from app.hope.config import AFTER_SALES_TERMS_VERSION
    from app.hope.clock import Clock,BJ_TZ
    from tests.pg_test_helper import make_test_hope_settings,isolated_test_schema
    from tests.test_hope_m5_http_e2e import _csrf,_enter
    with isolated_test_schema() as dsn:
        cfg=make_test_hope_settings(dsn);clock=Clock(datetime(2026,12,24,21,30,tzinfo=BJ_TZ))
        app=create_hope_app(cfg,clock=clock)
        with TestClient(app,base_url=cfg.public_base_url) as admin,TestClient(app,base_url=cfg.public_base_url) as buyer:
            session=admin.post("/api/hope/admin/login",headers={"Origin":cfg.public_base_url},json={"password":cfg.admin_password}).json()
            ah={"Origin":cfg.public_base_url,"X-CSRF-Token":session["csrf_token"]}
            bh=_csrf(_enter(buyer,"/h5","test-followup"))
            number=buyer.post("/api/hope/orders",headers=bh,json={"quote_day":"2026-12-24","seat_count":2,
                "unlock_date":"2027-12-24","checkout_intent":"test-followup-original","terms_version":AFTER_SALES_TERMS_VERSION,
                "displayed_terms_version": AFTER_SALES_TERMS_VERSION,
                "return_entry_saved": True, "agreed_after_sales":True}).json()["out_trade_no"]
            url="/api/hope/admin/orders/"+number+"/review-followups"
            data={"kind":"ORDER_CLOSE","state":"TAKEN","original_ref":number,"evidence_ref":"test-record-1",
                "next_check_at":(clock.now_utc()+timedelta(days=1)).isoformat()}
            assert admin.post(url,headers=ah,json=data).status_code==409
            with app.state.hope_pg.transaction() as c:
                assert c.execute("UPDATE background_jobs SET status='FAILED' WHERE dedupe_key=%s",("order_expire:"+number,)).rowcount==1
            assert admin.post(url,headers=ah,json=dict(data,original_ref="wrong")).status_code==409
            assert admin.post(url,headers=ah,json=dict(data,next_check_at=(clock.now_utc()+timedelta(days=32)).isoformat())).status_code==422
            for state in ("TAKEN","EVIDENCE_RECORDED","ESCALATED","REOPENED"):
                body=admin.post(url,headers=ah,json=dict(data,state=state)).json()
                assert body=={"recorded":True,"financial_state_changed":False},body
            items=admin.get(url).json()["items"]
            assert [x["state"] for x in items]==["REOPENED","ESCALATED","EVIDENCE_RECORDED","TAKEN"]
            assert all(x["original_ref"]==number and x["operator"] and x["checked_at"] for x in items)
            with app.state.hope_pg.transaction() as c:
                assert c.execute("SELECT pay_status FROM orders").fetchall()==[{"pay_status":"UNPAID"}]
                assert c.execute("SELECT id FROM refunds").fetchall()==[]
                assert c.execute("SELECT status FROM background_jobs WHERE dedupe_key=%s",("order_expire:"+number,)).fetchone()["status"]=="FAILED"


def test_bills_previous_day_response_cannot_replace_current_day():
    from test_hope_h5_browser_smoke import local_browser_server
    with local_browser_server() as (_,run):
        run("hope_consensus_bill_tabs.cjs")



def test_exports_use_chinese_font_with_real_glyphs_not_replacement_boxes():
    from app.hope.cards import _load_font
    font=_load_font(26)
    glyphs=[bytes(font.getmask(ch)) for ch in "愿开封远付请你"]
    assert all(any(g) for g in glyphs) and len(set(glyphs))==len(glyphs)


def test_invalid_and_used_scan_explicit_purchase_creates_only_organic_zero_commission():
    from test_hope_h5_browser_smoke import local_browser_server
    from tests.test_hope_m2_commerce import _seed_bound_vendor
    with local_browser_server() as (clock,run):
        state=run.app.state;code="ORG01_ABCDEFGHJK"
        _seed_bound_vendor(state.hope_pg,state.hope_pay_gw,state.hope_cfg,clock,"test-organic-vendor",code)
        run("hope_consensus_organic.cjs",HOPE_TEST_CODE=code)
        with state.hope_pg.transaction() as c:
            rows=c.execute("SELECT entry_source,commission_fen,buyer_user_id,distributor_id FROM orders ORDER BY id").fetchall()
            assert [(r["entry_source"],r["commission_fen"]) for r in rows]==[("ORGANIC",0),("DIRECT_SCAN",300),("RENEWAL",0),("DIRECT_SCAN",300)]
            assert rows[0]["buyer_user_id"]!=rows[1]["buyer_user_id"]==rows[2]["buyer_user_id"]
            assert [r["distributor_id"] is not None for r in rows]==[False,True,False,True]
