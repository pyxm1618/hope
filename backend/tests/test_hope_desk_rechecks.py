"""PR #34. Use real admin routes, the isolated database and synthetic channel receipts."""
import csv
from contextlib import contextmanager
from datetime import timedelta
from io import StringIO

from fastapi.testclient import TestClient
import pytest

from app.hope.orders import confirm_payment_from_wx_payload
from app.hope.profit_sharing import submit_after_sales_appeal
from app.hope.router import create_hope_app
from app.wechat_pay import PayResult
from test_hope_desk import BASE, _admin, _order, _request, _settle, _wx_paid
from test_hope_final_checkout import fixture  # noqa: F401
from test_hope_final_review_funds import order, split  # noqa: F401


@contextmanager
def clients(f):
    pg, gw, cfg, clock, buyer, *_ = f
    assert cfg.mock_mode
    app = create_hope_app(cfg, clock=clock, pay_gateway=gw, run_migrations=False)
    with TestClient(app,base_url=cfg.public_base_url) as admin, TestClient(app,base_url=cfg.public_base_url) as user:
        h = _admin(admin, cfg)
        user.get("/h5",params={"mock_openid":buyer["openid"]}).raise_for_status()
        yield admin,h,user,{"X-Hope-CSRF":user.get("/api/hope/session").json()["csrf"]}


def test_split_503_then_appeal_then_404_query_only_then_success(order,monkeypatch):
    pg,gw,cfg,clock,buyer,obj,paid=order
    confirm_payment_from_wx_payload(pg,cfg,clock,resource=paid)
    sends=[]
    create,query=gw.request_profitsharing,gw.query_profitsharing
    def lost_receipt(**params):
        sends.append(params["out_order_no"])
        create(**params)
        return PayResult(503,"",{})
    monkeypatch.setattr(gw,"request_profitsharing",lost_receipt)
    assert split(order)=="RETRY"
    no=obj["out_trade_no"]
    ap=submit_after_sales_appeal(pg,clock,order_out_trade_no=no,appellant_user_id=buyer["id"],
                                  reason_code="REFUND",reason_detail="退款申请")
    monkeypatch.setattr(gw,"query_profitsharing",lambda **kw:PayResult(404,"",{"code":"RESOURCE_NOT_EXISTS"}))
    assert split(order)=="PAUSED_FOR_HOLD"
    with clients(order) as (a,h,_,__):
        path=BASE+"/orders/"+no
        check="/api/hope/admin/orders/"+no+"/recheck-original-split"
        pending=a.get(path).json()
        assert pending["split_dispatched"] and pending["payout"]=="PROCESSING" and pending["blocked"]
        req=_request(1000,appeal_no=ap["appeal_no"],split_state=pending["split_state"])
        assert a.post(check,headers=h,json={}).status_code==409
        assert a.post(path+"/refund",headers=h,json=req).status_code==409
        monkeypatch.setattr(gw,"query_profitsharing",query)
        assert a.post(check,headers=h,json={}).status_code==200
        current=a.get(path).json()
        assert current["split_state"]=="SUCCESS" and not current["blocked"]
        assert a.post(path+"/refund",headers=h,json=req).status_code==409
        assert a.post(path+"/refund",headers=h,json=req|{"split_state":"SUCCESS"}).status_code==200
        assert sends==[current["split_no"]]


def test_verify_missing_actual_amount_only_by_original_receipt(fixture,monkeypatch):
    pg,gw,cfg,clock,buyer,create=fixture
    obj=create()
    proof=_wx_paid(obj,cfg,buyer["openid"],clock.now_bj())
    missing=proof|{"amount":{k:v for k,v in proof["amount"].items() if k!="payer_total"}}
    confirm_payment_from_wx_payload(pg,cfg,clock,resource=missing)
    with clients(fixture) as (a,h,_,__):
        path=BASE+"/orders/"+obj["out_trade_no"]
        item=a.get(path).json()
        assert item["channel_payment_verified"] and item["payer_total_fen"] is None and item["blocked"]
        monkeypatch.setattr(gw,"query_order",lambda **kw:PayResult(200,"",proof))
        stem="/api/hope/admin/orders/"+obj["out_trade_no"]
        a.post(stem+"/channel-check",headers=h,json={}).raise_for_status()
        assert a.get(path).json()["payer_total_fen"] is None
        a.post(stem+"/verify-original-payment",headers=h,json={}).raise_for_status()
        current=a.get(path).json()
        assert current["payer_total_fen"]==1000 and not current["blocked"]


@pytest.mark.parametrize("complete_by", ["notification", "query"])
def test_late_payment_recovers_only_the_missing_amount(fixture,monkeypatch,complete_by):
    pg,gw,cfg,clock,buyer,create=fixture
    obj=create()
    no=obj["out_trade_no"]
    paid=_wx_paid(obj,cfg,buyer["openid"],clock.now_bj())
    missing=paid|{"amount":{k:v for k,v in paid["amount"].items() if k!="payer_total"}}
    def notify(receipt):
        return confirm_payment_from_wx_payload(pg,cfg,clock,resource=receipt)
    notify(dict(out_trade_no=no,appid=cfg.wx_appid,mchid=cfg.wxpay_mchid,trade_state="CLOSED"))
    assert notify(missing)["pay_status"]=="ANOMALY_REVIEW"
    notify(paid|{"transaction_id":"unrelated"})
    with clients(fixture) as (a,h,_,__):
        path=BASE+"/orders/"+no
        verify="/api/hope/admin/orders/"+no+"/verify-original-payment"
        item=a.get(path).json()
        assert item["blocked"] and item["can_verify_original"] and item["payer_total_fen"] is None
        monkeypatch.setattr(gw,"query_order",lambda **kw: PayResult(200,"",missing))
        assert a.post(verify,headers=h,json={}).status_code==409
        monkeypatch.setattr(gw,"query_order",lambda **kw: PayResult(200,"",paid))
        if complete_by=="notification":
            notify(paid)
        else:
            assert a.post(verify,headers=h,json={}).json()["status"]=="VERIFIED_ORIGINAL"
        assert a.post(verify,headers=h,json={}).json()["status"]=="ALREADY_VERIFIED"
        notify(paid|{"amount":paid["amount"]|{"payer_total":123}})
        item=a.get(path).json()
        assert item["pay_status"]=="ANOMALY_REVIEW" and item["payer_total_fen"]==1000
        assert not item["can_verify_original"] and not item["blocked"]
        with pg.transaction() as c:
            assert not c.execute("SELECT 1 FROM experiences WHERE order_id=%s",(obj["order_id"],)).fetchone()
            assert not c.execute("SELECT 1 FROM refunds WHERE order_id=%s",(obj["order_id"],)).fetchone()
            assert not c.execute("SELECT 1 FROM profit_sharing_intents WHERE order_id=%s",(obj["order_id"],)).fetchone()
            assert c.execute("""SELECT count(*) n FROM audit_events WHERE event_type='LATE_PAYMENT_AMOUNT_VERIFIED'
                                AND resource_id=%s""",(no,)).fetchone()["n"]==1


@pytest.mark.parametrize("manual", [False,True])
def test_consultation_during_merchant_refund_does_not_start_another_claim(fixture,manual):
    pg,_,_,clock,_,_=fixture
    no=_order(fixture)
    if manual:
        clock.advance(days=366)
    with clients(fixture) as (admin,h,buyer,bh):
        req=_request(300,split_state="NONE")|{"reason":"内部依据"}
        r=admin.post(BASE+"/orders/"+no+"/refund",headers=h,json=req)
        assert r.json()["channel"]==("MANUAL_OFFLINE" if manual else "WECHAT_API")
        url="/api/hope/orders/"+no+"/case"
        for reason in ("OTHER","DELIVERY","DUPLICATE","REFUND"):
            body={"reason":reason,"message":"什么时候到账？"}
            first=buyer.post(url,headers=bh,json=body)
            assert first.status_code==200 and "appeal_no" not in first.json()
            assert buyer.post(url,headers=bh,json=body).json()["case_no"]==first.json()["case_no"]
        history=buyer.get(url)
        assert len(history.json()["items"])==4 and "内部依据" not in history.text
        with pg.transaction() as c:
            assert c.execute("SELECT count(*) n FROM after_sales_appeals").fetchone()["n"]==1
            assert c.execute("SELECT count(*) n FROM refunds").fetchone()["n"]==1


def test_first_internal_note_does_not_advance_legacy_public_version(fixture):
    pg,_,_,clock,buyer,_=fixture
    no=_order(fixture)
    claim=submit_after_sales_appeal(pg,clock,order_out_trade_no=no,appellant_user_id=buyer["id"],
                                    reason_code="REFUND",reason_detail="原始申诉")
    with clients(fixture) as (a,h,b,_):
        url="/api/hope/admin/cases/"+claim["appeal_no"]
        version=a.get(url).json()["last_public_id"]
        note=a.post(url,headers=h,json={"action":"NOTE","message":"仅内部记录"})
        assert note.json()["last_public_id"]==version==a.get(url).json()["last_public_id"]
        assert "仅内部记录" not in b.get("/api/hope/orders/"+no+"/case").text
        closed=a.post(url,headers=h,json={"action":"STATUS","status":"CLOSED","last_public_id":version})
        assert closed.status_code==200 and closed.json()["status"]=="CLOSED"


def test_future_payment_searchable_but_not_income(fixture):
    pg,gw,cfg,clock,buyer,create=fixture
    obj=create()
    late=_wx_paid(obj,cfg,buyer["openid"],clock.now_bj()+timedelta(days=1))
    assert confirm_payment_from_wx_payload(pg,cfg,clock,resource=late)["pay_status"]=="ANOMALY_REVIEW"
    with clients(fixture) as (a,h,_,__):
        report="/api/hope/admin/reports/orders"
        home=a.get(BASE).json()["summary"]
        assert home["gross_fen"]==0 and home["review_fen"]==1000
        for params in ({"simple":True},{"simple":True,"all_dates":True},
                       {"simple":True,"all_dates":True,"search":obj["out_trade_no"]}):
            result=a.get(report,params=params).json()
            assert result["summary"]["gross_fen"]==result["summary"]["reference_balance_fen"]==0
            assert result["summary"]["review_fen"]==1000 and len(result["items"])==1
            assert not result["items"][0]["paid_verified"]
            download=a.get(report+"/export",params=params|{"snapshot":result["snapshot"]})
            row=list(csv.reader(StringIO(download.content.decode("utf-8-sig"))))[3]
            assert row[5]=="付款待核" and row[12]=="未计入"
        assert not a.get(BASE+"/orders/"+obj["out_trade_no"]).json()["paid_verified"]


def test_public_replies_stay_with_round_and_close_requires_latest_public_message(fixture):
    no=_order(fixture)
    with clients(fixture) as (a,h,b,bh):
        def start(text):
            return b.post("/api/hope/orders/"+no+"/case",headers=bh,json={"reason":"REFUND","message":text}).json()
        first=start("第一轮")
        path="/api/hope/admin/cases/"+first["case_no"]
        def act(**fields):
            return a.post(path,headers=h,json=fields)
        def replies():
            return {ap["appeal_no"]:ap["latest_reply"] for ap in b.get("/api/hope/orders/mine").json()["items"][0]["appeals"]}
        def close(version):
            return act(action="STATUS",status="CLOSED",last_public_id=version)
        previous={}
        for msg in ("首次审核意见","第二次审核意见"):
            original=first["appeal_no"]
            previous[original]=msg
            last=act(action="REPLY",message=msg).json()["last_public_id"]
            a.post("/api/hope/admin/appeals/"+original+"/review",headers=h,
                   json={"decision":"REJECT","resolution_note":"核实后驳回"}).raise_for_status()
            act(action="NOTE",message="不公开的内部记录").raise_for_status()
            close(last).raise_for_status()
            second=start("继续申诉")
            assert second["case_no"]==first["case_no"] and original!=second["appeal_no"]
            assert replies()==previous|{second["appeal_no"]:None}
            first=second
        stale=a.get(path).json()["last_public_id"]
        follow="/api/hope/cases/"+first["case_no"]+"/messages"
        b.post(follow,headers=bh,json={"message":"刚补充的证明"}).raise_for_status()
        assert act(action="STATUS",status="CLOSED").status_code==409
        assert close(stale).status_code==409
        updated=a.get(path).json()
        assert updated["status"]!="CLOSED" and updated["entries"][-1]["body"]=="刚补充的证明"
        close(updated["last_public_id"]).raise_for_status()
        assert b.post(follow,headers=bh,json={"message":"已经结束"}).status_code==409


def test_merchant_refunds_separate_private_basis_from_receipt(fixture):
    no=_order(fixture)
    with clients(fixture) as (a,h,b,bh):
        req=_request(300,split_state="NONE")|{"reason":"仅内部处理依据","customer_note":"已为您办理"}
        path=BASE+"/orders/"+no+"/refund"
        a.post(path,headers=h,json=req).raise_for_status()
        assert a.post(path,headers=h,json=req|{"customer_note":"换一条"}).status_code==409
        for status in ("退款中","已退款"):
            mine=b.get("/api/hope/orders/mine").json()["items"][0]
            progress=b.get("/api/hope/orders/"+no+"/case").json()
            assert mine["appeals"]==progress["items"]==[]
            assert mine["merchant_refunds"]==progress["merchant_refunds"]
            item=mine["merchant_refunds"][0]
            assert item["amount_fen"]==300 and item["status"]==status and item["message"]=="已为您办理"
            assert "仅内部" not in str(mine)+str(progress)
            if status=="退款中":
                _settle(fixture)


def test_triggered_desk_controls_in_chrome(monkeypatch):
    """Use both the buyer page and the current operator entry, never /previous-admin."""
    import os
    import pytest
    from app.hope.auth import resolve_or_create_user
    from app.hope.ai_capacity import capacity_report
    from app.hope.codes_ops import change_code, inventory
    from app.hope.desk import order_detail
    from app.hope.desk_refunds import approve, RefundDecision
    from app.hope.orders import create_order
    from app.hope.profit_sharing import review_appeal_and_decide
    from app.hope.support_cases import _submit, BuyerCase
    from tests.test_hope_h5_browser_smoke import local_browser_server

    if os.getenv("HOPE_BROWSER_SMOKE")!="1":
        pytest.skip("requires isolated local Chromium")
    with local_browser_server(ai_day_attempt_budget=22000) as (clock,run):
        state=run.app.state
        pg,gw,cfg=state.hope_pg,state.hope_pay_gw,state.hope_cfg
        assert cfg.mock_mode
        with pg.transaction() as c:
            buyer=resolve_or_create_user(c,cfg,openid="desk-proof-buyer",now=clock.now_utc())

        def create(intent="original",**kwargs):
            return create_order(pg,gw,cfg,clock,buyer_user_id=buyer["id"],buyer_openid=buyer["openid"],
                seat_count=2,unlock_date_str="2027-12-24",checkout_intent=intent,agreed_after_sales=True,
                **({"entry_source":"ORGANIC"}|kwargs))

        f=(pg,gw,cfg,clock,buyer,create)
        partial=_order(f,True)
        initial=order_detail(pg,cfg,clock,gw,partial)
        req=RefundDecision(**(_request(800,split_state=initial["split_state"])|{"reason":"不对客的处理依据","customer_note":"退回部分费用"}))
        approve(pg,cfg,clock,gw,partial,req,"local")
        _settle(f)
        code=inventory(pg,clock,batch_id=None,limit=10,offset=0)[0]
        change_code(pg,clock,code=code["code"],version=code["version"],actor="qa",action="pause",
                    reason="普通收摊",pause_scope="NEW_ORDERS_ONLY")
        missing=create("missing",gift_only=True)
        proof=_wx_paid(missing,cfg,buyer["openid"],clock.now_bj())
        confirm_payment_from_wx_payload(pg,cfg,clock,resource=proof|{"amount":{
            k:v for k,v in proof["amount"].items() if k!="payer_total"}})
        monkeypatch.setattr(gw,"query_order",lambda **kw:PayResult(200,"",proof))
        original=create("complaint",gift_only=True)
        confirm_payment_from_wx_payload(pg,cfg,clock,resource=_wx_paid(original,cfg,buyer["openid"],clock.now_bj()))
        no=original["out_trade_no"]

        def claim(body):
            return _submit(pg,clock,no,"BUYER",{"uid":buyer["id"]},BuyerCase(reason="REFUND",message=body))
        first=claim("第一轮申请")
        with clients(f) as (admin,h,_,__):
            path="/api/hope/admin/cases/"+first["case_no"]
            r=admin.post(path,headers=h,json={"action":"REPLY","message":"首次审核意见"})
            r.raise_for_status()
            review_appeal_and_decide(pg,gw,cfg,clock,appeal_no=first["appeal_no"],reviewer_id="qa",
                decision="REJECT",resolution_note="首次拒绝")
            admin.post(path,headers=h,json={"action":"STATUS","status":"CLOSED",
                "last_public_id":r.json()["last_public_id"]}).raise_for_status()
        clock.advance(seconds=2)
        second=claim("第二轮申请")
        invalid=create("clock",gift_only=True)
        confirm_payment_from_wx_payload(pg,cfg,clock,
            resource=_wx_paid(invalid,cfg,buyer["openid"],clock.now_bj()+timedelta(days=1)))
        assert capacity_report(pg,cfg,clock)["protected"]==312
        run("hope_desk_rechecks.cjs",OPS_LOGIN=cfg.admin_password,PARTIAL=partial,MISSING=missing["out_trade_no"],
            ORIGINAL=no,SECOND=second["appeal_no"],FIRST=first["appeal_no"])
        assert capacity_report(pg,cfg,clock)["day_limit"]==22000
        _settle(f)
        assert order_detail(pg,cfg,clock,gw,partial)["refund_fen"]==1000


def test_appeal_during_live_split_recovers_without_redispatch_in_chrome(monkeypatch):
    import os
    import pytest
    from tests.test_hope_financial_state import _buyer, _checkout, _wx_paid_payload
    from tests.test_hope_h5_browser_smoke import local_browser_server

    if os.getenv("HOPE_BROWSER_SMOKE")!="1":
        pytest.skip("requires isolated local Chromium")
    with local_browser_server() as (clock,run):
        state=run.app.state
        pg,gw,cfg=state.hope_pg,state.hope_pay_gw,state.hope_cfg
        assert cfg.mock_mode
        buyer,ent=_buyer(pg,gw,cfg,clock,promo=True)
        obj=_checkout(pg,gw,cfg,clock,buyer,"desk-split-hold",ent)
        pay=_wx_paid_payload(obj,cfg,buyer["openid"],clock.now_bj())
        record=(pg,gw,cfg,clock,buyer,obj,pay)
        confirm_payment_from_wx_payload(pg,cfg,clock,resource=pay)
        create,query=gw.request_profitsharing,gw.query_profitsharing
        sends=[]
        def lost(**kwargs):
            sends.append(kwargs["out_order_no"])
            create(**kwargs)
            return PayResult(503,"",{})
        monkeypatch.setattr(gw,"request_profitsharing",lost)
        assert split(record)=="RETRY"
        no=obj["out_trade_no"]
        submit_after_sales_appeal(pg,clock,order_out_trade_no=no,appellant_user_id=buyer["id"],
                                  reason_code="REFUND",reason_detail="已发分账后申请退款")
        monkeypatch.setattr(gw,"query_profitsharing",lambda **kw:PayResult(404,"",{"code":"RESOURCE_NOT_EXISTS"}))
        assert split(record)=="PAUSED_FOR_HOLD"
        monkeypatch.setattr(gw,"query_profitsharing",query)
        run("hope_desk_rechecks.cjs",OPS_LOGIN=cfg.admin_password,HOLD=no)
        assert len(sends)==1
        with pg.transaction() as c:
            assert c.execute("SELECT status FROM profit_sharing_intents WHERE order_id=%s",
                             (obj["order_id"],)).fetchone()["status"]=="SUCCESS"
            assert c.execute("SELECT count(*) AS n FROM refunds WHERE order_id=%s AND requested_fen=1000",
                             (obj["order_id"],)).fetchone()["n"]==1


def test_consultation_after_settlement_and_reopen(fixture):
    no=_order(fixture)
    with clients(fixture) as (a,h,b,bh):
        path="/api/hope/orders/"+no+"/case"
        inquiry={"reason":"REFUND","message":"3 元什么时候到账？","refund_consultation":True}
        assert b.post(path,headers=bh,json=inquiry).status_code==409
        a.post(BASE+"/orders/"+no+"/refund",headers=h,json=_request(300,split_state="NONE")).raise_for_status()
        assert b.get(path).json()["merchant_refunds"][0]["status"]=="退款中"
        _settle(fixture)
        first=b.post(path,headers=bh,json=inquiry).json()
        assert "appeal_no" not in first
        assert b.post(path,headers=bh,json=inquiry).json()["case_no"]==first["case_no"]
        case="/api/hope/admin/cases/"+first["case_no"]
        reply=a.post(case,headers=h,json={"action":"REPLY","message":"3 元已退回"}).json()
        a.post(case,headers=h,json={"action":"NOTE","message":"仅运营可见"}).raise_for_status()
        def mine():
            return b.get("/api/hope/orders/mine").json()["items"][0]
        assert mine()["consultation_reply"]=="3 元已退回" and not mine()["appeals"]
        a.post(case,headers=h,json={"action":"STATUS","status":"CLOSED",
            "last_public_id":reply["last_public_id"]}).raise_for_status()
        new=b.post(path,headers=bh,json={"reason":"REFUND","message":"另申请核对余款"}).json()
        assert new["case_no"]==first["case_no"] and new["appeal_no"]
        assert "仅运营可见" not in str(new)
        assert mine()["consultation_reply"] is None and mine()["appeals"][0]["latest_reply"] is None
        a.post(case,headers=h,json={"action":"REPLY","message":"正在核对余款"}).raise_for_status()
        assert mine()["appeals"][0]["latest_reply"]=="正在核对余款"
