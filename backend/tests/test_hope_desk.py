"""Three-page operator desk: real database, local browser and synthetic payment worker."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import os
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from app.hope.agreements import VENDOR_VERSION
from app.hope.auth import issue_promo_entitlement_for_scan
from app.hope.jobs import claim_due_jobs
from app.hope.orders import confirm_payment_from_wx_payload
from app.hope.profit_sharing import execute_refund_job, submit_after_sales_appeal
from app.hope.router import create_hope_app
from app.hope.support_cases import _submit, BuyerCase
from tests import test_hope_ops_acceptance as example
from tests.test_hope_h5_browser_smoke import local_browser_server
from tests.test_hope_final_checkout import fixture  # noqa: F401
from tests.test_hope_stall_bind import stall  # noqa: F401
from tests.test_hope_last_five import _admin
from tests.test_hope_review_regressions import _wx_paid, _seed_vendor

BASE="/api/hope/admin/desk"


def _order(fixture, promoted=False):
    pg,gw,cfg,clock,buyer,create=fixture
    if promoted:
        _seed_vendor(pg,gw,cfg,clock)
        with pg.transaction() as c:
            token,*_=issue_promo_entitlement_for_scan(c,buyer_user_id=buyer["id"],
                buyer_openid=buyer["openid"],promo_code="RV001_ABCDEFGHJK",now=clock.now_utc())
        order=create(entry_source="DIRECT_SCAN",promo_entitlement_token=token)
    else:
        order=create()
    fact=_wx_paid(order,cfg,buyer["openid"],clock.now_bj())
    confirm_payment_from_wx_payload(pg,cfg,clock,resource=fact)
    return order["out_trade_no"]


def _request(fen=1000, **kwargs):
    return dict(request_id=str(uuid4()),approved_fen=fen,remaining_fen=1000,
                refund_basis="PAYMENT_ERROR",reason="本地核实重复扣款",**kwargs)


def _settle(fixture):
    pg,gw,cfg,clock,*_=fixture
    for outcome in ("PROCESSING","SUCCESS"):
        jobs=claim_due_jobs(pg,job_types=["REFUND_EXECUTE"],worker_id="desk",clock=clock)
        assert len(jobs)==1
        assert execute_refund_job(pg,gw,clock,jobs[0],cfg=cfg)["outcome"]==outcome
        clock.advance(seconds=16)


@pytest.mark.parametrize("promoted",[False,True])
def test_direct_refund_replays_one_request_and_settles_once(fixture,promoted):
    pg,gw,cfg,clock,*_=fixture
    order_no=_order(fixture,promoted)
    path=BASE+"/orders/"+order_no
    app=create_hope_app(cfg,clock=clock,pay_gateway=gw,run_migrations=False)
    with TestClient(app,base_url=cfg.public_base_url) as client:
        assert client.get(path).status_code==401
        headers=_admin(client,cfg)
        item=client.get(path).json()
        assert item["remaining_fen"]==1000 and not item["blocked"]
        body=_request(split_state=item["split_state"])
        def post(payload):
            return client.post(path+"/refund",headers=headers,json=payload)
        assert post(body|{"approved_fen":0}).status_code==422
        assert post(body|{"approved_fen":1001}).status_code==422
        assert post(body|{"remaining_fen":990}).status_code==409
        with pg.transaction() as c:
            assert not c.execute("SELECT id FROM after_sales_appeals").fetchall()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(post,[body,body]))
        assert [r.status_code for r in results]==[200,200]
        assert sorted(r.json()["repeated"] for r in results)==[False,True]
        assert post(body|{"approved_fen":990}).status_code==409
        assert post(body|{"request_id":str(uuid4())}).status_code==409
        assert client.get(path).json()["remaining_fen"]==0
        _settle(fixture)
        result=client.get(path).json()
        assert result["refund_fen"]==1000 and result["expected_fen"]==0
        assert len(result["refunds"])==1 and result["refunds"][0]["status"]=="SUCCESS"
        assert post(body).json()["repeated"]
        assert post(body|{"request_id":str(uuid4())}).status_code==409
        if promoted:
            assert result["payout"]=="CANCELLED"


def test_existing_claim_and_partial_remaining_limit(fixture):
    pg,gw,cfg,clock,buyer,_=fixture
    no=_order(fixture)
    ap=submit_after_sales_appeal(pg,clock,order_out_trade_no=no,appellant_user_id=buyer["id"],
                                  reason_code="REFUND",reason_detail="模拟部分退")
    path=BASE+"/orders/"+no
    app=create_hope_app(cfg,clock=clock,pay_gateway=gw,run_migrations=False)
    with TestClient(app,base_url=cfg.public_base_url) as client:
        headers=_admin(client,cfg)
        body=_request(425,split_state="NONE")
        def refund(payload):
            return client.post(path+"/refund",headers=headers,json=payload)
        assert refund(body).status_code==409
        assert refund(body|{"appeal_no":ap["appeal_no"]}).status_code==200
        _settle(fixture)
        current=client.get(path).json()
        assert current["remaining_fen"]==575 and current["refund_fen"]==425
        assert refund(body).status_code==409
        assert refund(_request(576,split_state="NONE")|{"remaining_fen":575}).status_code==422
        assert refund(_request(575,split_state="NONE")|{"remaining_fen":575}).status_code==200
        _settle(fixture)
        assert client.get(path).json()["refund_fen"]==1000


@pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE")!="1",reason="requires local Chrome")
def test_operator_desk_browser(monkeypatch):
    @contextmanager
    def seeded(start):
        with local_browser_server(ai_day_attempt_budget=52000) as (clock,run):
            clock.set(start)
            state=run.app.state
            pg,cfg=state.hope_pg,state.hope_cfg
            assert cfg.mock_mode
            yield pg,state.hope_pay_gw,cfg,clock
            with pg.transaction("api") as c:
                row=c.execute("SELECT out_trade_no,buyer_user_id FROM orders WHERE checkout_intent='acceptance_n1'").fetchone()
            _submit(pg,clock,row["out_trade_no"],"BUYER",{"uid":row["buyer_user_id"]},
                    BuyerCase(reason='OTHER',message='模拟反馈'))
            run("hope_desk.cjs",OPS_LOGIN=cfg.admin_password,ORDER=row["out_trade_no"])
            with pg.transaction() as c:
                assert c.execute("SELECT count(*) AS n FROM refunds WHERE requested_fen=425").fetchone()["n"]==1
    monkeypatch.setattr(example,"_env",seeded)
    example.test_operations_acceptance_document_example()


def test_adding_note_preserves_only_the_current_activation(stall):
    client,state,clock,code,other=stall
    headers=_admin(client,state.hope_cfg)
    for number in (code,other):
        issue=client.post(f"/api/hope/admin/codes/{number}/activation-code",headers=headers,json={"version":1})
        assert issue.status_code==200
        result=client.post(BASE+"/stalls/"+number+"/note",headers=headers,json={"version":2,"note":"东门花摊"})
        assert result.status_code==200
        assert issue.json()["activation_code"] not in client.get(BASE).text
        if number==other:
            assert client.post(BASE+"/stalls/"+number+"/cancel",headers=headers,json={"version":3}).status_code==200
        client.get("/q/"+number,params={"mock_openid":"test-stall-"+number[:7]})
        csrf=client.get("/api/hope/vendor/bind").json()["csrf"]
        bound=client.post("/api/hope/vendor/bind",headers={"X-Hope-CSRF":csrf},json={
            "activation_code":issue.json()["activation_code"].lower(),"agreed":True,"terms_version":VENDOR_VERSION})
        if number==code:
            assert bound.status_code==200 and bound.json()["state"]=="BOUND"
        else:
            assert bound.status_code==400
    rows={r["code"]:r for r in client.get(BASE).json()["stalls"]}
    assert rows[code]["available"] and rows[code]["vendor_id"] and rows[code]["note"]=="东门花摊"
    assert rows[other]["can_issue"] and rows[other]["stage"]=="已撤销"


def test_legacy_appeal_has_one_public_conversation_and_no_extra_refunds(fixture):
    pg,gw,cfg,clock,buyer,_=fixture
    no=_order(fixture)
    claim=submit_after_sales_appeal(pg,clock,order_out_trade_no=no,appellant_user_id=buyer['id'],
                                    reason_code='REFUND',reason_detail='旧单想查进度')
    app=create_hope_app(cfg,clock=clock,pay_gateway=gw,run_migrations=False)
    with TestClient(app,base_url=cfg.public_base_url) as admin:
        headers=_admin(admin,cfg)
        home=admin.get(BASE).json()
        assert len(home['threads'])==1 and home['threads'][0]['preview']=='旧单想查进度'
        path='/api/hope/admin/cases/'+claim['appeal_no']
        assert admin.get(path).json()['entries'][0]['body']=='旧单想查进度'
        answer=admin.post(path,headers=headers,json=dict(action='REPLY',message='请补充时间')).json()
        thread=answer['case_no']
        admin.post(path,headers=headers,json=dict(action='NOTE',message='内部备注仅自己可见')).raise_for_status()
        support='/api/hope/cases/'+thread+'/messages'
        with TestClient(app,base_url=cfg.public_base_url) as customer:
            customer.get('/h5?mock_openid=mock_buyer')
            hdr={'X-Hope-CSRF':customer.get('/api/hope/session').json()['csrf']}
            history=customer.get('/api/hope/orders/'+no+'/case').json()['items']
            assert len(history)==1
            assert [x['body'] for x in history[0]['entries']]==['旧单想查进度','请补充时间']
            for _ in range(2):
                result=customer.post(support,headers=hdr,json={'message':'昨天下午'})
                assert result.status_code==200 and len(result.json()['entries'])==3
            assert admin.get(BASE).json()['threads'][0]['last_actor']=='BUYER'
            admin.post(path,headers=headers,json=dict(action='REPLY',message='已经核实')).raise_for_status()
            history=customer.get('/api/hope/orders/'+no+'/case').json()['items']
            assert [x['body'] for x in history[0]['entries']]==['旧单想查进度','请补充时间','昨天下午','已经核实']
            assert admin.get(BASE).json()['threads'][0]['last_actor']=='ADMIN'
            admin.post(path,headers=headers,json=dict(action='STATUS',status='CLOSED',last_public_id=admin.get(path).json()['last_public_id'])).raise_for_status()
            assert customer.post(support,headers=hdr,json={'message':'补充'}).status_code==409
        with pg.transaction() as c:
            assert c.execute('SELECT count(*) AS n FROM after_sales_appeals').fetchone()['n']==1
            assert c.execute('SELECT count(*) AS n FROM refunds').fetchone()['n']==0


def test_refund_remainder_after_verified_cap_hold(fixture):
    pg,gw,cfg,clock,*_=fixture
    no=_order(fixture,True)
    path=BASE+'/orders/'+no
    with TestClient(create_hope_app(cfg,clock=clock,pay_gateway=gw,run_migrations=False),
                    base_url=cfg.public_base_url) as c:
        h=_admin(c,cfg)
        def send(body):
            return c.post(path+'/refund',json=body,headers=h)
        first=_request(800,split_state=c.get(path).json()['split_state'])
        assert send(first).status_code==200
        assert send(first|{'request_id':str(uuid4())}).status_code==409
        _settle(fixture)
        detail=c.get(path).json()
        assert not detail['split_dispatched'] and detail['remainder_only'] and not detail['blocked']
        assert detail['remaining_fen']==200 and detail['refund_fen']==800
        final=_request(200,split_state="MANUAL_REVIEW")|{'remaining_fen':200}
        assert send(final|{'approved_fen':100}).status_code==409
        assert send(final).status_code==200 and send(final).json()['repeated']
        assert send(final|{'request_id':str(uuid4())}).status_code==409
        _settle(fixture)
        assert send(final).json()['repeated']
        done=c.get(path).json()
        assert done['remaining_fen']==0 and done['refund_fen']==1000
        assert done['split_state']=='CANCELLED' and done['expected_fen']==0
        assert len(done['refunds'])==2
