"""Real local HTTP/PG regression of independently reproduced cross-version findings."""
import os
from datetime import datetime, timedelta
import pytest
from fastapi import HTTPException
from app.hope import experiences as ex
from app.hope.profit_sharing import (
    _compute_committed_refund_fen, authorize_closed_refund_followup,
    complete_manual_offline_refund, execute_profit_share_job,
)
from app.hope.privacy_cases import scoped_delete
from app.hope.reporting import ORDER_BASE
from app.hope.jobs import claim_due_jobs
from app.hope.orders import create_order,confirm_payment_from_wx_payload
from app.hope.auth import resolve_or_create_user
from tests.test_hope_financial_state import START,_env,_buyer,_wx_paid_payload
from tests.pg_test_helper import guide_test_wish
from tests.test_hope_m4_ai_sms_ops import _buy_paid
from fastapi.testclient import TestClient
from app.wechat_pay import PayResult
from app.hope.profit_sharing import review_appeal_and_decide, submit_after_sales_appeal, handle_refund_notify_resource
from tests.test_hope_wechat_reminder import setup
from tests.test_hope_final_review_recovery import _admin

def test_refund_queue_serialization(setup):
    state,c,clock,path=setup
    pg,cfg,gw=state.hope_pg,state.hope_cfg,state.hope_pay_gw
    assert cfg.mock_mode
    with pg.transaction() as db:
        o=db.execute("select * from orders").fetchone()
    ap=submit_after_sales_appeal(pg,clock,order_out_trade_no=o['out_trade_no'],appellant_user_id=o['buyer_user_id'],reason_code='REFUND',reason_detail='synthetic')
    f=review_appeal_and_decide(pg,gw,cfg,clock,appeal_no=ap['appeal_no'],reviewer_id='synthetic',decision="APPROVE_REFUND", refund_basis="CONTRACTUAL", reason="原单售后凭据已核对",approved_refund_fen=1000)['refund']['out_refund_no']
    closed=dict(mchid=cfg.wxpay_mchid,out_trade_no=o['out_trade_no'],transaction_id=o['transaction_id'],out_refund_no=f,refund_id='mock-r',status='CLOSED',amount=dict(currency='CNY',total=1000,refund=1000))
    handle_refund_notify_resource(pg,cfg,clock,resource={**closed,'refund_status':'CLOSED'})
    gw.query_refund=lambda **kw:PayResult(200,'{}',closed)
    admin=TestClient(c.app,base_url=cfg.public_base_url,raise_server_exceptions=False)
    ah=_admin(admin,cfg)
    url='/api/hope/admin/financial-review-queue'
    before=admin.get(url,headers=ah)
    sent=admin.post('/api/hope/admin/refunds/'+f+'/closed-followup',json={},headers=ah)
    after=admin.get(url,headers=ah)
    assert before.status_code==200 and sent.status_code==200 and after.status_code==200
    assert next(row for row in before.json()['refunds'] if row['out_refund_no']==f)['closed_manual_authorized_at'] is None
    timestamp=next(row for row in after.json()['refunds'] if row['out_refund_no']==f)['closed_manual_authorized_at']
    assert datetime.fromisoformat(timestamp)==clock.now_utc()
    admin.close()

@pytest.mark.parametrize('amount', [300,750])
def test_partial_overlap_before_payout(amount):
    with _env(START) as (pg,gw,cfg,clock):
        assert cfg.mock_mode
        buyer,ent=_buyer(pg,gw,cfg,clock,promo=True)
        o=create_order(pg,gw,cfg,clock,buyer_user_id=buyer['id'],buyer_openid=buyer['openid'],seat_count=3,unlock_date_str='2027-12-24',checkout_intent='overlap_test',agreed_after_sales=True,entry_source='DIRECT_SCAN',promo_entitlement_token=ent)
        paid=_wx_paid_payload(o,cfg,buyer['openid'],START)
        confirm_payment_from_wx_payload(pg,cfg,clock,resource=paid)
        ap=submit_after_sales_appeal(pg,clock,order_out_trade_no=o['out_trade_no'],appellant_user_id=buyer['id'],reason_code='REFUND',reason_detail='synthetic')
        ref=review_appeal_and_decide(pg,gw,cfg,clock,appeal_no=ap['appeal_no'],reviewer_id='synthetic',decision="APPROVE_REFUND", refund_basis="CONTRACTUAL", reason="原单售后凭据已核对",approved_refund_fen=amount)['refund']['out_refund_no']
        closed=dict(mchid=cfg.wxpay_mchid,out_trade_no=o['out_trade_no'],transaction_id=paid['transaction_id'],out_refund_no=ref,refund_id='mock-r2',status='CLOSED',amount=dict(currency='CNY',total=1500,refund=amount))
        handle_refund_notify_resource(pg,cfg,clock,resource={**closed,'refund_status':'CLOSED'})
        gw.query_refund=lambda **kw:PayResult(200,'{}',closed)
        authorize_closed_refund_followup(pg,gw,cfg,clock,out_refund_no=ref,operator_id='audit')
        done=complete_manual_offline_refund(pg,clock,out_refund_no=ref,actual_refund_fen=amount,manual_voucher='offline-case',operator_id='audit',cfg=cfg)
        res=handle_refund_notify_resource(pg,cfg,clock,resource={**closed,'refund_status':'SUCCESS','success_time':clock.now_bj().isoformat()})
        with pg.transaction() as db:
            st=db.execute("select refund_fen,expected_fen,payout,payment,anomaly_reason from ("+ORDER_BASE+") q",dict(asof=clock.now_utc())).fetchone()
        clock.advance(seconds=100)
        jobs=claim_due_jobs(pg,job_types=['PROFIT_SHARE'],worker_id='audit',clock=clock)
        calls=[];old=gw.request_profitsharing
        def paymock(**kw):
            calls.append(kw['amount_fen'])
            return old(**kw)
        gw.request_profitsharing=paymock
        for job in jobs:
            execute_profit_share_job(pg,gw,cfg,clock,job)
        assert not calls
        assert done['status']=='MANUAL_COMPLETED'
        assert res['outcome']=='OVERLAPPING_CHANNEL_REFUND'
        assert st['refund_fen']==amount*2
        assert st['expected_fen']==0 and st['payout']=='VERIFY'
        with pg.transaction() as db:
            row=db.execute('select id,amount_fen from orders where out_trade_no=%s',(o['out_trade_no'],)).fetchone()
            assert row['amount_fen']-_compute_committed_refund_fen(db,row['id'])==1500-2*amount
        duplicate=handle_refund_notify_resource(pg,cfg,clock,resource={**closed,'refund_status':'SUCCESS','success_time':clock.now_bj().isoformat()})
        assert duplicate['idempotent']


@pytest.mark.parametrize('stage',['before_claim','claimed','jointly_sealed'])
def test_delete_v2_invite(stage):
    with _env(START) as (pg,gw,cfg,clock):
        assert cfg.mock_mode
        cipher=cfg.build_cipher()
        b,_=_buyer(pg,gw,cfg,clock)
        with pg.transaction() as db:g=resolve_or_create_user(db,cfg,openid='another-user',now=clock.now_utc())
        eid=_buy_paid(pg,gw,cfg,clock,b)['experience_id']
        s=ex.list_sent_seats(pg,clock,buyer_user_id=b['id'],experience_id=eid)['seats'][0]['seat_id']
        with pg.transaction() as db:v=db.execute('select version from seats where id=%s',(s,)).fetchone()['version']
        i=ex.create_self_write_invite(pg,cipher,clock,buyer_user_id=b['id'],seat_id=s,expected_seat_version=v,sender_display_name='buyer',recipient_label='friend',attached_note_body='synthetic',confirmed_explicitly=True)
        def claim():return ex.confirm_claim_invite(pg,cipher,clock,token=i['token'],claimer_user_id=g['id'],claimer_display_name='guest')
        who=dict(user_id=g['id'],seat_id=s)
        if stage!='before_claim':
            claim()
            guide_test_wish(pg,cfg,clock,g['id'],s)
            d=ex.get_or_init_draft(pg,cipher,clock,**who)
            draft_before=d['current_wish']
            reply=ex.save_reply(pg,cipher,clock,**who,invite_id=d['invite_id'],expected_reply_version=d['reply_version'],expected_draft_version=d['draft_version'],body='synthetic',signature='guest')
            if stage=='jointly_sealed':
                ex.confirm_seal_wish(pg,cipher,clock,**who,expected_invite_id=d['invite_id'],expected_reply_version=reply['reply_version'],expected_draft_version=d['draft_version'],confirmed_explicitly=True)

        r=ex.delete_own_private_content(pg,clock,user_id=b['id'],impact_acknowledged=True,experience_id=eid)
        assert ex.preview_self_write_invite(pg,clock,token=i['token'],viewer_user_id=g['id'])['status']==('CLAIMABLE' if stage=='before_claim' else 'ALREADY_MINE')
        clock.advance(seconds=2)
        with pg.transaction() as db: receipt=scoped_delete(db,uid=b['id'],eid=eid,request_no=r['request_no'],now=clock.now_utc(),actor='operator')
        preview=ex.preview_self_write_invite(pg,clock,token=i['token'],viewer_user_id=g['id'])['status']
        assert receipt['status']=='COMPLETED'
        if stage=='before_claim':
            assert preview=='REVOKED'
            with pytest.raises(HTTPException) as e:claim()
            assert e.value.status_code==409
            with pg.transaction() as db:
                seat=db.execute('SELECT * FROM seats WHERE id=%s',(s,)).fetchone()
            assert seat['status']=='AVAILABLE' and seat['version']>v and seat['holder_user_id'] is None
        elif stage=='claimed':
            assert preview=='PAIR_UNAVAILABLE'
            with pytest.raises(HTTPException) as e:claim()
            assert e.value.status_code==409
            preserved=ex.get_or_init_draft(pg,cipher,clock,**who)
            assert preserved['status']=='PAIR_UNAVAILABLE' and preserved['current_wish']==draft_before
            with pytest.raises(HTTPException) as e:guide_test_wish(pg,cfg,clock,g['id'],s)
            assert e.value.status_code==409
            with pytest.raises(HTTPException) as e:
                ex.save_reply(pg,cipher,clock,**who,invite_id=d['invite_id'],expected_reply_version=reply['reply_version'],expected_draft_version=d['draft_version'],body='synthetic2',signature='guest')
            assert e.value.status_code==409
            with pg.transaction() as db:
                own=db.execute('SELECT reply_encrypted FROM wish_drafts WHERE seat_id=%s',(s,)).fetchone()
                seat=db.execute('SELECT holder_user_id,status FROM seats WHERE id=%s',(s,)).fetchone()
            assert own['reply_encrypted'] and seat=={'holder_user_id':g['id'],'status':'CLAIMED'}
        else:
            assert preview=='ALREADY_MINE' and ex.get_or_init_draft(pg,cipher,clock,**who)['status']=='SEALED'
            with pg.transaction() as db:
                delivered=db.execute("SELECT body_encrypted,recipient_user_id FROM sealed_notes WHERE experience_id=%s AND status='BOUND'",(eid,)).fetchall()
            assert len(delivered)==2 and {n['recipient_user_id'] for n in delivered}=={b['id'],g['id']} and all(n['body_encrypted'] for n in delivered)

def test_return_card_offer_and_png_share_identical_v2_clock_boundary(setup):
    state,client,clock,_=setup
    pg,cfg,gw=state.hope_pg,state.hope_cfg,state.hope_pay_gw
    from tests.test_hope_m5_http_e2e import _enter
    with TestClient(client.app,base_url=cfg.public_base_url) as holder:
        ses=_enter(holder,'/h5','clock-boundary-owner')
        buyer={'id':ses['user_id'],'openid':'clock-boundary-owner'}
        eid=_buy_paid(pg,gw,cfg,clock,buyer,intent='boundary-card')['experience_id']
        paid=clock.now_utc()
        for offset,allowed in [(-61,False),(-60,True),(0,True),(30*86400-1,True),(30*86400,False)]:
            # Keep OAuth session valid with a normal re-entry at each time.
            clock.set(paid+timedelta(seconds=offset))
            _enter(holder,'/h5','clock-boundary-owner')
            item=ex.list_my_wishes(pg,clock,user_id=buyer['id'],experience_id=eid)['items'][0]
            assert item['can_save_return_card'] is allowed
            assert holder.get(f'/api/hope/experiences/{eid}/return-card.png').status_code==(200 if allowed else 404)
            assert not item['can_share_reminder_card']
            assert holder.get(f'/api/hope/experiences/{eid}/return-card.png?reminder=true').status_code==404
        assert client.get(f'/api/hope/experiences/{eid}/return-card.png').status_code in (401,404)


@pytest.mark.skipif(os.environ.get('HOPE_BROWSER_SMOKE')!='1',reason='enable Chromium smoke')
@pytest.mark.parametrize('stale_editor',[False,True])
def test_claimed_friend_can_read_own_draft_and_request_help_after_completed_donor_deletion(stale_editor):
    from tests.test_hope_h5_browser_smoke import local_browser_server
    with local_browser_server() as (clock,run):
        state=run.app.state
        pg,cfg=state.hope_pg,state.hope_cfg
        assert cfg.mock_mode
        cipher=cfg.build_cipher()
        with pg.transaction() as db:
            donor,friend,other=[resolve_or_create_user(db,cfg,openid='mock-support-'+s,now=clock.now_utc())
                                for s in ('donor','friend','other')]
        eid=_buy_paid(pg,state.hope_pay_gw,cfg,clock,donor,intent='local-help')['experience_id']
        seat=ex.list_sent_seats(pg,clock,buyer_user_id=donor['id'],experience_id=eid)['seats'][0]
        inv=ex.create_self_write_invite(pg,cipher,clock,buyer_user_id=donor['id'],seat_id=seat['seat_id'],
            expected_seat_version=seat['seat_version'],sender_display_name='测试发信方',recipient_label='测试朋友',
            attached_note_body='这段不应显示',confirmed_explicitly=True)
        ex.confirm_claim_invite(pg,cipher,clock,token=inv['token'],claimer_user_id=friend['id'],claimer_display_name='测试收信方')
        guide_test_wish(pg,cfg,clock,friend['id'],seat['seat_id'])
        preserved=ex.get_or_init_draft(pg,cipher,clock,user_id=friend['id'],seat_id=seat['seat_id'])['current_wish']
        request=ex.delete_own_private_content(pg,clock,user_id=donor['id'],impact_acknowledged=True,experience_id=eid)
        clock.advance(seconds=2)
        if stale_editor:
            # A real administrator completes the existing pending request
            # while the previous editor remains open in a separate context.
            run('hope_pr8_blocked_invite.cjs',INV=inv['token'],EID=str(eid),WISH=preserved,
                STALE='1',RECEIPT=request['request_no'],ADMIN_PASSWORD=cfg.admin_password)
        else:
            with pg.transaction() as db:
                scoped_delete(db,uid=donor['id'],eid=eid,request_no=request['request_no'],now=clock.now_utc(),actor='synthetic')
            run('hope_pr8_blocked_invite.cjs',INV=inv['token'],EID=str(eid),WISH=preserved)
        outsider=ex.preview_self_write_invite(pg,clock,token=inv['token'],viewer_user_id=other['id'])
        assert outsider['status']!='PAIR_UNAVAILABLE' and not {'seat_id','experience_id'}&outsider.keys()
        assert ex.get_or_init_draft(pg,cipher,clock,user_id=friend['id'],seat_id=seat['seat_id'])['current_wish']==preserved
        with pg.transaction() as db:
            rows=db.execute('SELECT author_role,author_user_id FROM support_cases').fetchall()
        assert rows==[{'author_role':'COMPANION','author_user_id':friend['id']}]
