"""Offline only: keep exact-owner recovery and operator evidence checks auditable."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event
from datetime import timedelta
import json

import pytest
from tests.pg_test_helper import guide_test_wish
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.hope.ai_guide import AIGuideService, MockAIGuideProvider
from app.hope.experiences import confirm_seal_wish, get_or_init_draft, restart_wish_topic, save_wish_draft
from app.hope.orders import confirm_payment_from_wx_payload
from app.hope.router import create_hope_app
from app.wechat_pay import PayResult, WeChatPayError
from test_hope_final_checkout import fixture  # noqa: F401 - exact scoped server fixture
from test_hope_review_regressions import _wx_paid


def _client_session(client, buyer):
    assert client.get('/h5',params={'mock_openid':buyer}).status_code==200
    return {'X-Hope-CSRF':client.get('/api/hope/session').json()['csrf']}


def test_explicit_payment_preparation_is_same_order_and_never_pays(fixture, monkeypatch):
    pg,gw,cfg,clock,b,create=fixture
    app=create_hope_app(cfg,clock=clock,pay_gateway=gw,run_migrations=False)
    underway,release=Event(),Event()
    sent,looked=[],[]
    base_send=gw.create_miniprogram_payment
    def send(**kwargs):
        sent.append(kwargs)
        if len(sent)==1:
            underway.set()
            assert release.wait(6)
            raise WeChatPayError('offline fixture',status_code=503,raw_body='',retryable=True)
        return base_send(**kwargs)
    def query(**kwargs):
        looked.append(kwargs)
        return PayResult(404,'',{'code':'ORDER_NOT_EXIST'})
    monkeypatch.setattr(gw,'create_miniprogram_payment',send)
    monkeypatch.setattr(gw,'query_order',query)
    monkeypatch.setattr(gw,'close_order',lambda **kw:pytest.fail('prepare may not close'))
    with TestClient(app) as owner, TestClient(app) as stranger, ThreadPoolExecutor(max_workers=1) as executor:
        valid=_client_session(owner,b['openid']); foreign=_client_session(stranger,'other-offline-buyer')
        inflight=executor.submit(create)
        try:
            assert underway.wait(6)
            no=sent[0]['out_trade_no']; path=f'/api/hope/orders/{no}/prepare'
            assert stranger.post(path,headers=foreign,json={}).status_code==404
            assert owner.post(path,json={}).status_code==403
            pending=owner.post(path,headers=valid,json={})
            assert pending.status_code==202 and pending.json()['prepay_retry_available']
            assert not pending.json()['pay_params'] and not looked and len(sent)==1
        finally:
            release.set()
        with pytest.raises(HTTPException, match='暂未能发起'):
            inflight.result(timeout=6)
        lookup=owner.get(f'/api/hope/orders/{no}')
        assert lookup.json()['prepay_retry_available'] and len(sent)==1
        ready=owner.post(path,headers=valid,json={})
        assert ready.status_code==200 and ready.json()['pay_params']
        assert ready.json()['out_trade_no']==no and sent==[sent[0],sent[0]]
        with pg.transaction() as c:
            assert c.execute('SELECT out_trade_no,pay_status FROM orders').fetchall()==[{'out_trade_no':no,'pay_status':'UNPAID'}]
            assert not c.execute('SELECT id FROM experiences').fetchone()


def test_refund_query_crossing_365_days_settles_lease_without_resending(fixture, monkeypatch):
    from app.hope.profit_sharing import submit_after_sales_appeal, review_appeal_and_decide, execute_refund_job
    from app.hope.jobs import claim_due_jobs
    pg,gw,cfg,clock,b,create=fixture
    order=create(); paid_at=clock.now_utc()
    confirm_payment_from_wx_payload(pg,cfg,clock,resource=_wx_paid(order,cfg,b['openid'],clock.now_bj()))
    ap=submit_after_sales_appeal(pg,clock,order_out_trade_no=order['out_trade_no'],appellant_user_id=b['id'],reason_code='REFUND',reason_detail='合成超时边界原单退款')
    ref=review_appeal_and_decide(pg,gw,cfg,clock,appeal_no=ap['appeal_no'],reviewer_id='fixture',decision="APPROVE_REFUND", refund_basis="CONTRACTUAL", reason="原单售后凭据已核对",approved_refund_fen=300)['refund']
    with pg.transaction() as c:
        c.execute("UPDATE refunds SET status='PROCESSING',external_dispatched=TRUE WHERE out_refund_no=%s",(ref['out_refund_no'],))
    clock.set(paid_at+timedelta(days=365,seconds=-1))
    def query(**kwargs):
        assert kwargs['out_refund_no']==ref['out_refund_no']
        clock.advance(seconds=2)
        return PayResult(404,'',{'code':'RESOURCE_NOT_EXISTS'})
    monkeypatch.setattr(gw,'query_refund',query)
    monkeypatch.setattr(gw,'create_refund',lambda **kw:pytest.fail('crossed time limit: no money operation'))
    job=claim_due_jobs(pg,job_types=['REFUND_EXECUTE'],worker_id='fixture',clock=clock)[0]
    assert execute_refund_job(pg,gw,clock,job,cfg=cfg)['outcome']=='REFUND_WINDOW_EXPIRED_QUERY_ONLY'
    with pg.transaction() as c:
        assert c.execute('SELECT status,lease_until FROM background_jobs WHERE id=%s',(job.id,)).fetchone()=={'status':'PENDING','lease_until':None}
        assert c.execute('SELECT out_refund_no,requested_fen,channel,status FROM refunds').fetchall()==[
           {'out_refund_no':ref['out_refund_no'],'requested_fen':300,'channel':'WECHAT_API','status':'UNKNOWN_PENDING_QUERY'}]


@pytest.mark.parametrize('feature',['zero-budget','tone-followed-by-manual','tone-then-confirmed-new-topic'])
def test_ai_label_requires_a_real_assisted_turn(fixture,feature):
    pg,_,cfg,clock,b,create=fixture
    order=create(); confirmed=confirm_payment_from_wx_payload(pg,cfg,clock,resource=_wx_paid(order,cfg,b['openid'],clock.now_bj()))
    with pg.transaction() as c:
        seat=c.execute("SELECT id FROM seats WHERE experience_id=%s AND role='BUYER'",(confirmed['experience_id'],)).fetchone()['id']
    cipher=cfg.build_cipher(); draft=get_or_init_draft(pg,cipher,clock,user_id=b['id'],seat_id=seat)
    provider=MockAIGuideProvider()
    service=AIGuideService(pg,cipher,replace(cfg,ai_day_attempt_budget=0) if feature=='zero-budget' else cfg,clock,provider=provider)
    if feature=='zero-budget':
        result=service.submit_turn(user_id=b['id'],seat_id=seat,request_id='disabled-synthetic',user_input='手动先写下愿望',observed_draft_version=draft['draft_version'])
        assert result['preserved_input']=='手动先写下愿望' and result['current_wish']=='手动先写下愿望' and provider.call_count==0
        with pg.transaction() as c:
            assert c.execute('SELECT mode FROM wish_drafts WHERE seat_id=%s',(seat,)).fetchone()['mode']=='HANDWRITTEN'
            assert not c.execute('SELECT step_no FROM ai_turns WHERE seat_id=%s',(seat,)).fetchone()
        draft['draft_version']=result['draft_version']
    else:
        begun=save_wish_draft(pg,cipher,clock,user_id=b['id'],seat_id=seat,wish_text='写得很好，现在想换个语气',expected_draft_version=draft['draft_version'])
        change=service.switch_tone_once(user_id=b['id'],seat_id=seat,request_id='tone-synthetic',target_tone='gentle',observed_draft_version=begun['draft_version'])
        draft['draft_version']=change['draft_version']
        draft=save_wish_draft(pg,cipher,clock,user_id=b['id'],seat_id=seat,wish_text=change['candidate_wish'],expected_draft_version=draft['draft_version'],adopt_tone_step=change['guide_step'])
        if feature=='tone-then-confirmed-new-topic':
            draft=restart_wish_topic(pg,clock,user_id=b['id'],seat_id=seat,expected_draft_version=draft['draft_version'],
                        expected_step=change['guide_step'],confirmed_explicitly=True)
    manual=save_wish_draft(pg,cipher,clock,user_id=b['id'],seat_id=seat,wish_text='我自己把最后一句改成这样',expected_draft_version=draft['draft_version'])
    with pytest.raises(HTTPException) as blocked:
        confirm_seal_wish(pg,cipher,clock,user_id=b['id'],seat_id=seat,confirmed_explicitly=True,expected_draft_version=manual['draft_version'])
    assert blocked.value.status_code==409
    with pg.transaction() as c:
        assert not c.execute('SELECT id FROM sealed_wishes WHERE seat_id=%s',(seat,)).fetchone()
    version=guide_test_wish(pg,cfg,clock,b['id'],seat)
    confirm_seal_wish(pg,cipher,clock,user_id=b['id'],seat_id=seat,confirmed_explicitly=True,expected_draft_version=version)
    with pg.transaction() as c:
        assert c.execute('SELECT ai_assisted_label FROM sealed_wishes WHERE seat_id=%s',(seat,)).fetchone()['ai_assisted_label']


def test_only_confirmed_finite_financial_diagnostics_and_alias_are_returned():
    from app.hope.financial_diagnostics import safe_financial_reason, split_log_json
    assert safe_financial_reason('VERIFIED_WX_CLOSED:private context')=='VERIFIED_WX_CLOSED'
    assert safe_financial_reason('GATE_STATUS_PENDING')=='GATE_STATUS_PENDING'
    assert safe_financial_reason('GATE_STATUS_private context')=='PROVIDER_ERROR'
    assert json.loads(split_log_json('{"code":"SYSTEMERROR","state":"private context","unsplit_amount":15}'))=={'code':'SYSTEM_ERROR','unsplit_amount':15}


def test_historical_paid_verification_needs_exact_existing_channel_fact(fixture,monkeypatch):
    from app.hope.orders import verify_legacy_paid_order
    pg,gw,cfg,clock,b,create=fixture
    order=create(); proof=_wx_paid(order,cfg,b['openid'],clock.now_bj())
    confirm_payment_from_wx_payload(pg,cfg,clock,resource=proof)
    with pg.transaction() as c:
        c.execute('UPDATE orders SET channel_payment_verified=FALSE,first_confirmed_at=NULL WHERE id=%s',(order['order_id'],))
    monkeypatch.setattr(gw,'create_refund',lambda **kw:pytest.fail('proof must not create refunds'))
    def verify():
        return verify_legacy_paid_order(pg,gw,cfg,clock,out_trade_no=order['out_trade_no'],operator_id='fixture')
    for response in (PayResult(404,'',{'code':'ORDER_NOT_EXIST'}),
                     PayResult(200,'',dict(proof,payer={'openid':'other-synthetic'})),
                     PayResult(200,'',dict(proof,transaction_id='different-synthetic'))):
        monkeypatch.setattr(gw,'query_order',lambda **kw:response)
        with pytest.raises(HTTPException,match='待核'):
            verify()
        with pg.transaction() as c:
            assert not c.execute('SELECT channel_payment_verified FROM orders').fetchone()['channel_payment_verified']
    monkeypatch.setattr(gw,'query_order',lambda **kw:PayResult(200,'',proof))
    assert verify()=={'status':'VERIFIED_ORIGINAL'}
    assert verify()=={'status':'ALREADY_VERIFIED'}
    with pg.transaction() as c:
        assert not c.execute('SELECT id FROM refunds').fetchone()
        assert c.execute("SELECT count(*) AS n FROM audit_events WHERE event_type='HISTORICAL_ORIGINAL_PAYMENT_VERIFIED'").fetchone()['n']==1
        assert c.execute('SELECT count(*) AS n FROM experiences').fetchone()['n']==1


def test_slow_sms_does_not_block_next_financial_poll_or_spawn_another_sender(monkeypatch):
    from app.hope import worker
    from types import SimpleNamespace
    blocked,released,finance_progress,stop=Event(),Event(),Event(),Event()
    calls=[]
    def sms(**kwargs):
        calls.append(kwargs);blocked.set();assert released.wait(4)
        return []
    cycles=[]
    def funds(*args,**kwargs):
        assert kwargs['include_sms'] is False
        cycles.append(kwargs)
        assert blocked.wait(3)
        if len(cycles)==2:
            finance_progress.set();stop.set()
        return {'jobs':[{'offline':True}]}
    monkeypatch.setattr(worker,'run_worker_cycle',funds)
    with ThreadPoolExecutor(max_workers=1) as executor:
        run=executor.submit(worker.run_background_lanes,None,None,SimpleNamespace(dispatch_due_reminders=sms),None,None,worker_id='fixture',stop=stop)
        try:
            assert finance_progress.wait(3) and not run.done()
        finally:
            stop.set();released.set()
        run.result(timeout=3)
    assert len(cycles)==2 and calls==[{'worker_id':'fixture-sms','limit':1}]


def test_vendor_phase_a_and_watch_disagree_only_with_real_unfreeze_evidence(fixture):
    from app.hope.auth import issue_promo_entitlement_for_scan
    from app.hope.bill_jobs import list_local_alerts, run_operational_alert_scan
    from app.hope.jobs import claim_due_jobs
    from app.hope.profit_sharing import (execute_profit_share_job, submit_after_sales_appeal,
                                        review_appeal_and_decide, handle_refund_notify_resource)
    from test_hope_review_regressions import _seed_vendor
    pg,gw,cfg,clock,b,create=fixture
    _seed_vendor(pg,gw,cfg,clock)
    with pg.transaction() as c:
        entitlement,*_=issue_promo_entitlement_for_scan(c,buyer_user_id=b['id'],buyer_openid=b['openid'],
                            promo_code='RV001_ABCDEFGHJK',now=clock.now_utc())
    order=create(entry_source='DIRECT_SCAN',promo_entitlement_token=entitlement)
    pay=_wx_paid(order,cfg,b['openid'],clock.now_bj())
    confirm_payment_from_wx_payload(pg,cfg,clock,resource=pay)
    clock.advance(minutes=3)
    with pg.transaction() as c:
        c.execute("UPDATE orders SET pay_status='ANOMALY_REVIEW' WHERE id=%s",(order['order_id'],))
    job=claim_due_jobs(pg,job_types=['PROFIT_SHARE'],worker_id='phase-a',clock=clock)[0]
    assert execute_profit_share_job(pg,gw,cfg,clock,job)=={'outcome':'PAUSED'}
    with pg.transaction() as c:
        assert c.execute('SELECT status,request_dispatched FROM profit_sharing_intents').fetchone()=={'status':'PAUSED','request_dispatched':False}
        assert c.execute('SELECT status,lease_until FROM background_jobs WHERE id=%s',(job.id,)).fetchone()=={'status':'PAUSED','lease_until':None}
        c.execute("UPDATE orders SET pay_status='PAID' WHERE id=%s",(order['order_id'],))
    ap=submit_after_sales_appeal(pg,clock,order_out_trade_no=order['out_trade_no'],appellant_user_id=b['id'],reason_code='REFUND',reason_detail='合成全额退款')
    rf=review_appeal_and_decide(pg,gw,cfg,clock,appeal_no=ap['appeal_no'],reviewer_id='fixture',decision="APPROVE_REFUND", refund_basis="CONTRACTUAL", reason="原单售后凭据已核对",approved_refund_fen=order['amount_fen'])['refund']
    assert handle_refund_notify_resource(pg,cfg,clock,resource=dict(mchid=cfg.wxpay_mchid,refund_status='SUCCESS',
        out_trade_no=order['out_trade_no'],out_refund_no=rf['out_refund_no'],refund_id='TEST-RF-WATCH',transaction_id=pay['transaction_id'],
        amount=dict(total=order['amount_fen'],refund=order['amount_fen'],payer_refund=order['amount_fen'])))['outcome']=='SUCCESS'
    with pg.transaction() as c:
        c.execute("UPDATE profit_sharing_intents SET status='UNFROZEN',unfreeze_executed=TRUE WHERE order_id=%s",(order['order_id'],))
    run_operational_alert_scan(pg,cfg,clock)
    assert not [r for r in list_local_alerts(pg,cfg)['alerts'] if r['signal']=='SPLIT_REVIEW']
    with pg.transaction() as c:
        c.execute("UPDATE profit_sharing_intents SET unfreeze_executed=FALSE WHERE order_id=%s",(order['order_id'],))
    clock.advance(minutes=3);run_operational_alert_scan(pg,cfg,clock)
    assert any(r['signal']=='SPLIT_REVIEW' for r in list_local_alerts(pg,cfg)['alerts'])
    with pg.transaction() as c:
        # A partial refund cannot turn a verified unfreeze into a normal total refund.
        c.execute("UPDATE profit_sharing_intents SET unfreeze_executed=TRUE WHERE order_id=%s",(order['order_id'],))
        c.execute("UPDATE orders SET pay_status='PAID' WHERE id=%s",(order['order_id'],))
        c.execute("""UPDATE refunds SET requested_fen=requested_fen-100,actual_refund_fen=actual_refund_fen-100,
                     channel_customer_refund_fen=channel_customer_refund_fen-100 WHERE order_id=%s""",(order['order_id'],))
    clock.advance(minutes=3);run_operational_alert_scan(pg,cfg,clock)
    assert any(r['signal']=='SPLIT_REVIEW' for r in list_local_alerts(pg,cfg)['alerts'])
    with pg.transaction() as c:
        c.execute("UPDATE profit_sharing_intents SET status='MANUAL_REVIEW' WHERE order_id=%s",(order['order_id'],))
    clock.advance(minutes=3);run_operational_alert_scan(pg,cfg,clock)
    assert [r['order_ref'] for r in list_local_alerts(pg,cfg)['alerts'] if r['signal']=='SPLIT_REVIEW']==[order['out_trade_no']]


@pytest.mark.parametrize('first_kind',['delivery','refund'])
def test_support_and_delivery_requests_do_not_misattach_original_receipt(fixture,first_kind):
    from app.hope.profit_sharing import submit_after_sales_appeal
    pg,gw,cfg,clock,b,create=fixture
    order=create(); no=order['out_trade_no']
    confirm_payment_from_wx_payload(pg,cfg,clock,resource={'appid':cfg.wx_appid,'mchid':cfg.wxpay_mchid,
                                           'out_trade_no':no,'trade_state':'CLOSED'})
    confirm_payment_from_wx_payload(pg,cfg,clock,resource=_wx_paid(order,cfg,b['openid'],clock.now_bj()))
    app=create_hope_app(cfg,clock=clock,pay_gateway=gw,run_migrations=False)
    with TestClient(app) as owner:
        headers=_client_session(owner,b['openid'])
        def support():
            return owner.post(f'/api/hope/orders/{no}/case',headers=headers,json={'reason':'REFUND','message':'合成退款申请'})
        def delivery():
            return owner.post(f'/api/hope/orders/{no}/appeals',headers=headers,
                              json={'reason_code':'REQUEST_LATE_FULFILLMENT','reason_detail':'合成补发申请'})
        actions={'refund':support,'delivery':delivery}
        prior=actions[first_kind]();assert prior.status_code==200
        next_kind='refund' if first_kind=='delivery' else 'delivery'
        conflict=actions[next_kind]();assert conflict.status_code==409 and '原工单' in conflict.json()['detail']
        with pg.transaction() as c:
            assert c.execute('SELECT count(*) AS n FROM support_cases').fetchone()['n']==(first_kind=='refund')
            reason='REFUND' if first_kind=='refund' else 'REQUEST_LATE_FULFILLMENT'
            assert c.execute('SELECT reason_code,appeal_no FROM after_sales_appeals').fetchall()==[{'reason_code':reason,'appeal_no':prior.json()['appeal_no']}]


def test_return_card_shares_existing_read_budget(fixture):
    pg,gw,cfg,clock,b,create=fixture
    order=create(); paid=confirm_payment_from_wx_payload(pg,cfg,clock,resource=_wx_paid(order,cfg,b['openid'],clock.now_bj()))
    app=create_hope_app(cfg,clock=clock,pay_gateway=gw,run_migrations=False)
    with TestClient(app) as owner:
        _client_session(owner,b['openid'])
        with pg.transaction() as c:
            c.execute("INSERT INTO hope_high_cost_windows(user_id,operation,used,starts_at) VALUES(%s,'card-render',45,%s)",
                      (b['id'],clock.now_utc().replace(second=0,microsecond=0)))
        assert owner.get(f"/api/hope/experiences/{paid['experience_id']}/return-card.png").status_code==429


def test_positive_daily_cap_retains_existing_manual_body_and_original(fixture):
    pg,_,cfg,clock,b,create=fixture
    o=create(); paid=confirm_payment_from_wx_payload(pg,cfg,clock,resource=_wx_paid(o,cfg,b['openid'],clock.now_bj()))
    with pg.transaction() as c:
        seat=c.execute("SELECT id FROM seats WHERE experience_id=%s AND role='BUYER'",(paid['experience_id'],)).fetchone()['id']
        c.execute('INSERT INTO ai_daily_budgets(budget_date,attempts) VALUES(%s,1)',(clock.now_bj().date(),))
    cipher=cfg.build_cipher(); initial=get_or_init_draft(pg,cipher,clock,user_id=b['id'],seat_id=seat)
    written=save_wish_draft(pg,cipher,clock,user_id=b['id'],seat_id=seat,wish_text='已存在的手写正文',
                            original_input='已存在的原话',expected_draft_version=initial['draft_version'])
    provider=MockAIGuideProvider();svc=AIGuideService(pg,cipher,replace(cfg,ai_day_attempt_budget=1),clock,provider=provider)
    blocked=svc.submit_turn(user_id=b['id'],seat_id=seat,request_id='known-exhausted',user_input='新的补充想法',observed_draft_version=written['draft_version'])
    assert blocked['error_code']=='AI_DAILY_BUDGET' and blocked['guide_available'] is False
    assert blocked['preserved_input']=='已存在的原话' and blocked['current_wish']=='已存在的手写正文'
    assert blocked['draft_version']==written['draft_version'] and provider.call_count==0
    with pg.transaction() as c:
        assert c.execute('SELECT mode FROM wish_drafts WHERE seat_id=%s',(seat,)).fetchone()['mode']=='HANDWRITTEN'
        for table in ('ai_turns','ai_usage_ledger','ai_seat_budgets'):
            assert c.execute(f'SELECT count(*) AS n FROM {table}').fetchone()['n']==0


def test_last_daily_attempt_commit_does_not_leave_an_ai_thread_for_the_other_seat(fixture):
    from threading import Barrier
    from app.hope.auth import resolve_or_create_user
    from app.hope.orders import create_order
    pg,gw,cfg,clock,b,create=fixture
    with pg.transaction() as c:
        other=resolve_or_create_user(c,cfg,openid='second-budget-race',now=clock.now_utc())
    orders=[create(),create_order(pg,gw,cfg,clock,buyer_user_id=other['id'],buyer_openid=other['openid'],
        seat_count=2,unlock_date_str='2027-12-24',checkout_intent='second-budget-race',agreed_after_sales=True,entry_source='ORGANIC')]
    cipher=cfg.build_cipher(); cases=[]
    for buyer,order in zip([b,other],orders):
        paid=confirm_payment_from_wx_payload(pg,cfg,clock,resource=_wx_paid(order,cfg,buyer['openid'],clock.now_bj()))
        with pg.transaction() as c:
            seat=c.execute("SELECT id FROM seats WHERE experience_id=%s AND role='BUYER'",(paid['experience_id'],)).fetchone()['id']
        cases.append((buyer['id'],seat))
    fence=Barrier(2); provider=MockAIGuideProvider(); svc=AIGuideService(pg,cipher,replace(cfg,ai_day_attempt_budget=1,ai_max_concurrency=2),clock,provider=provider)
    def enter(pair):
        buyer,seat=pair;fence.wait(timeout=4)
        return seat,svc.submit_turn(user_id=buyer,seat_id=seat,request_id='first',user_input='我的独立手写起点')
    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes=list(executor.map(enter,cases))
    losers=[(seat,result) for seat,result in outcomes if result.get('error_code')=='AI_DAILY_BUDGET']
    assert len(losers)==1 and provider.call_count==1
    lost,result=losers[0]
    assert result['current_wish']=='我的独立手写起点' and result['guide_step']==0 and not result['guide_available']
    with pg.transaction() as c:
        assert c.execute('SELECT attempts FROM ai_daily_budgets').fetchone()['attempts']==1
        assert c.execute('SELECT mode FROM wish_drafts WHERE seat_id=%s',(lost,)).fetchone()['mode']=='HANDWRITTEN'
        for table in ('ai_turns','ai_usage_ledger','ai_seat_budgets'):
            assert c.execute(f'SELECT count(*) AS n FROM {table} WHERE seat_id=%s',(lost,)).fetchone()['n']==0


def test_live_oauth_entry_gate_uses_actual_asgi_scheme_not_forwarded_headers(fixture,monkeypatch):
    from app.hope import router
    from app.hope.sms import MockSmsProvider
    pg,gw,cfg,_,_,_=fixture
    import base64
    live=replace(cfg,base=replace(cfg.base,mock_mode=False),app_env='staging',sms_provider='tencent',encryption_keys_raw='fixture='+base64.urlsafe_b64encode(bytes(range(32))).decode())
    # Isolate the real HTTP middleware and OAuth cookie from startup material;
    # the staged deployment and provider configuration have their own tests.
    monkeypatch.setattr(router,'validate_hope_settings',lambda cfg:None)
    monkeypatch.setattr(router,'PgDatabase',lambda *a,**kw:pg)
    dispatched=[]
    def redirect(cfg,**kw):
        dispatched.append(kw)
        return '/offline-oauth-fixture','synthetic-flow-state'
    monkeypatch.setattr(router,'build_oauth_redirect',redirect)
    app=router.create_hope_app(live,pay_gateway=gw,ai_provider=MockAIGuideProvider(),sms_provider=MockSmsProvider(),run_migrations=False)
    for path in ('/q/fixture-code','/vendor'):
        with TestClient(app,base_url='http://testserver') as http, TestClient(app,base_url='https://testserver') as https:
            blocked=http.get(path,headers={'X-Forwarded-Proto':'https'},follow_redirects=False)
            assert blocked.status_code==403 and 'set-cookie' not in blocked.headers
            assert blocked.headers['Cache-Control'].startswith('no-store')
            approved=https.get(path,follow_redirects=False)
            assert approved.status_code==303 and 'secure' in approved.headers['Set-Cookie'].lower()
    assert [it['entry'] for it in dispatched] == ['DIRECT_SCAN','ORGANIC']
