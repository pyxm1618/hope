"""Consumer and operator boundary contracts exercised only with synthetic records."""
import os,sys,json,pytest
from pathlib import Path
from datetime import datetime,timedelta
from dataclasses import replace
from fastapi import HTTPException
from fastapi.testclient import TestClient
from app.hope import experiences as ex, cards
from app.hope.clock import BJ_TZ,Clock
from app.hope.auth import resolve_or_create_user,issue_promo_entitlement_for_scan
from app.hope.reporting import project_usage_for_connection
from app.hope.code_inventory_facts import inventory_totals
from app.hope.ai_guide import AIGuideService,MockAIGuideProvider
from app.hope.router import create_hope_app
from app.hope.crypto import FieldCipher,CryptoError
from app.hope.crypto_migrate import _try_reencrypt
from app.wechat_pay import WeChatPayGateway
from tests.pg_test_helper import observed_draft_version,isolated_test_schema,make_test_hope_settings
from tests.test_hope_m2_commerce import _env,_seed_bound_vendor
from tests.test_hope_m3_experiences import _buy_legacy_experience
from tests.test_hope_financial_state import START,_buyer,_checkout,_wx_paid_payload,confirm_payment_from_wx_payload
from tests.test_hope_wechat_reminder import setup,synthetic_provider,choice
from tests.test_hope_wish_guidance import writer
from tests.test_hope_m5_http_e2e import _enter,_csrf
from tests.test_hope_m4_ai_sms_ops import _buy_paid
def test_09_14_28():
    with isolated_test_schema() as dsn:
        cfg=make_test_hope_settings(dsn);clock=Clock(START)
        app=create_hope_app(cfg,clock=clock)
        o=cfg.public_base_url
        with TestClient(app,base_url=o,raise_server_exceptions=False) as c,TestClient(app,base_url=o,raise_server_exceptions=False) as admin:
            pg=app.state.hope_pg
            def post(path,params):return admin.post('/api/hope/admin/'+path,json=params,headers={'Origin':o})
            status=post('login',{'password':'invalid-fixture'}).status_code
            with pg.transaction() as conn:
                assert status==401 and conn.execute('select sum(attempts) n from hope_admin_login_limits').fetchone()['n']==1
                assert conn.execute("select count(*) n from audit_events where event_type='ADMIN_LOGIN_FAILED'").fetchone()['n']==1
            ah={'Origin':o,'X-CSRF-Token':post('login',{'password':cfg.admin_password}).json()['csrf_token']}
            info=_enter(c,'/h5','new_fictional')
            c.headers.update(_csrf(info))
            oid=_buy_paid(pg,app.state.hope_pay_gw,cfg,clock,dict(id=info['user_id'],openid='new_fictional'))['experience_id']
            with pg.transaction() as conn:
                key=conn.execute('select o.out_trade_no from orders o join experiences e on e.order_id=o.id where e.id=%s',(oid,)).fetchone()['out_trade_no']
            url='/api/hope/orders/'+key+'/case'
            def send(txt):return c.post(url,json={'reason':'REFUND','message':txt})
            odd=send('资料'+chr(0)+'内容')
            assert odd.status_code==422 and "资料" not in odd.text
            first=send('first').json()
            assert send('我的补充🙂\n第二行').status_code==200 and send('我的补充🙂\n第二行').status_code==200
            with pg.transaction() as conn:
                assert conn.execute("select count(*) as n from support_case_entries where kind='MESSAGE'").fetchone()['n']==2
            def reject(ap):return admin.post('/api/hope/admin/appeals/'+ap+'/review',headers=ah,json={'decision':'REJECT','resolution_note':'fixture'})
            assert reject(first['appeal_no']).status_code==200
            assert admin.post('/api/hope/admin/cases/'+first['case_no'],json={'action':'STATUS','status':'CLOSED'},headers=ah).status_code==200
            new=send('new reason').json()
            r=reject(new['appeal_no'])
            assert (new['status'],new['appeal_status'],first['appeal_no']==new['appeal_no'],r.status_code)==('SUBMITTED','SUBMITTED',False,200)

def test_10():
    import secrets
    keys={'prev':secrets.token_bytes(32),'new':secrets.token_bytes(32)}
    a=FieldCipher(keys,'prev');b=FieldCipher(keys,'new')
    ct=a.encrypt_text('synthetic',aad='fixture:1')
    new,changed=_try_reencrypt(b,ct,new_aad='fixture:1',legacy_aads=[])
    try:FieldCipher({'new':keys['new']},'new').decrypt_text(new,aad='fixture:1');only_new=True
    except CryptoError:only_new=False
    try:_try_reencrypt(b,'bad',new_aad='dist:fixture_openid:phone',legacy_aads=[])
    except CryptoError as err:has_id='fixture_openid' in str(err)
    assert changed and only_new and not has_id

def test_11_12():
    with _env(START) as (pg,gw,cfg,clock):
        cipher=cfg.build_cipher()
        cfg=replace(cfg,ai_day_attempt_budget=1000)
        for i in range(10):
            with pg.transaction() as con:
                b,g=[resolve_or_create_user(con,cfg,openid=f'synth_{i}_{k}',now=clock.now_utc()) for k in ('buyer','friend')]
            eid=_buy_legacy_experience(pg,gw,cfg,clock,b)['experience_id']
            seat=ex.list_my_wishes(pg,clock,user_id=b['id'])['items'][0]['my_seat_id']
            people=[(b['id'],seat)]
            if i==0:
                sid=ex.list_sent_seats(pg,clock,buyer_user_id=b['id'],experience_id=eid)['seats'][0]['seat_id']
                inv=ex.create_self_write_invite(pg,cipher,clock,buyer_user_id=b['id'],seat_id=sid,sender_display_name='buyer',recipient_label='friend')
                ex.confirm_claim_invite(pg,cipher,clock,token=inv['token'],claimer_user_id=g['id'],claimer_display_name='friend')
                people.append((g['id'],sid))
            for user,s in people:
                ex.save_wish_draft(pg,cipher,clock,user_id=user,seat_id=s,wish_text='fixture')
                ex.confirm_seal_wish(pg,cipher,clock,user_id=user,seat_id=s,expected_draft_version=observed_draft_version(pg,s),confirmed_explicitly=True)
        clock.set(datetime(2027,12,25,tzinfo=BJ_TZ))
        def read():
            with pg.transaction() as conn:
                x=project_usage_for_connection(conn,clock.now_utc())
                return {k:x[k] for k in ['due','buyer_sealed','invited_sealed']}|dict(actual=conn.execute('select count(*) n from sealed_wishes where not deleted_by_owner').fetchone()['n'])
        first=read();assert first['buyer_sealed'] is None and first['invited_sealed'] is None and first['due'] is None
        ex.delete_own_private_content(pg,clock,user_id=b['id'],impact_acknowledged=True)
        second=read();assert second['actual']==10 and second['buyer_sealed'] is None

def test_16_17():
    import pytest
    with _env(START) as (pg,gw,cfg,clock):
        cipher=cfg.build_cipher()
        b,_=_buyer(pg,gw,cfg,clock)
        with pg.transaction() as conn:g=resolve_or_create_user(conn,cfg,openid='visitor',now=clock.now_utc())
        eid=_buy_paid(pg,gw,cfg,clock,b)['experience_id']
        seat=ex.list_sent_seats(pg,clock,buyer_user_id=b['id'],experience_id=eid)['seats'][0]
        sid=seat['seat_id']
        with pg.transaction() as conn:v=conn.execute('select version from seats where id=%s',(sid,)).fetchone()['version']
        def make(who,version):return ex.create_self_write_invite(pg,cipher,clock,buyer_user_id=who['id'],seat_id=sid,expected_seat_version=version,sender_display_name='buyer',recipient_label='friend',attached_note_body='synthetic',confirmed_explicitly=True)
        def revoke(who,version):return ex.revoke_self_write_invite(pg,clock,buyer_user_id=who['id'],seat_id=sid,expected_seat_version=version)
        def codes(f,n):
            a=[]
            for version in [n,n+1]:
                try:f(g,version);a.append(200)
                except HTTPException as e:a.append(e.status_code)
            return a
        create=codes(make,v)
        invitation=make(b,v)
        close=codes(revoke,v+1)
        with pytest.raises(HTTPException) as denied:
            revoke(b,v+1)
        assert denied.value.status_code==409
        rc=ex.preview_self_write_invite(pg,clock,token=invitation['token'],viewer_user_id=g['id'])
        assert create==[403,403] and close==[403,403]
        assert rc['status']=='CLAIMABLE' and rc['recipient_label']=='friend'

def test_26():
    with _env(START) as (pg,gw,cfg,clock):
        code='DEMO_ONLY_ABCDEFGHJK'
        _seed_bound_vendor(pg,gw,cfg,clock,'fake_seller',code)
        with pg.transaction() as c:
            user=resolve_or_create_user(c,cfg,openid='fixture',now=clock.now_utc())
            c.execute("INSERT INTO code_batches(id,request_id,name,created_by,created_at) VALUES(2,'stall-pilot-20261222-b','test','fixture',%s)",(clock.now_utc(),))
            c.execute("UPDATE promo_codes SET label='HP2-001', inventory_batch_id=2, delivered_at=%s WHERE code=%s",(clock.now_utc(),code))
            a=inventory_totals(c,clock.now_utc())
            auth=issue_promo_entitlement_for_scan(c,buyer_user_id=user['id'],buyer_openid=user['openid'],promo_code=code,now=clock.now_utc())[0]
            assert a['available']==0 and not auth and a['ever_bound']==1



