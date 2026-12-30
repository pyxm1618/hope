"""Pinned payment evidence; ordinary synthetic orders only, no remote provider."""
from datetime import timedelta
from dataclasses import replace

import pytest

from app.wechat_pay import PayResult
from app.hope.jobs import claim_due_jobs
from app.hope.profit_sharing import (execute_profit_share_job, submit_after_sales_appeal,
                                      review_appeal_and_decide, handle_refund_notify_resource)
from app.hope.reporting import ORDER_BASE
from tests.test_hope_financial_state import START, _env, _buyer, _checkout, _wx_paid_payload, confirm_payment_from_wx_payload


@pytest.fixture
def order():
    with _env(START) as (pg, gw, cfg, clock):
        buyer, ent = _buyer(pg, gw, cfg, clock, promo=True)
        obj = _checkout(pg, gw, cfg, clock, buyer, "final-funds", ent)
        pay = _wx_paid_payload(obj, cfg, buyer["openid"], START)
        yield pg, gw, cfg, clock, buyer, obj, pay


def split(order, alternate=None):
    pg, gw, cfg, clock, *_ = order
    clock.advance(seconds=100)
    rows = claim_due_jobs(pg, job_types=["PROFIT_SHARE"], worker_id="finance", clock=clock)
    assert len(rows) == 1
    return execute_profit_share_job(pg, gw, alternate or cfg, clock, rows[0])["outcome"]


@pytest.mark.parametrize("variant,expected", [("absent","MANUAL_REVIEW"), ("invalid","MANUAL_REVIEW"),
                                              ("merchant","MANUAL_REVIEW"), ("discount","SUCCESS")])
def test_split_original_evidence(order,variant,expected):
    pg, gw, cfg, clock, buyer, obj, pay = order
    if variant == "absent": pay["amount"].pop("payer_total")
    if variant == "invalid": pay["amount"]["payer_total"] = 1001
    if variant == "discount": pay["amount"]["payer_total"] = 700
    confirm_payment_from_wx_payload(pg,cfg,clock,resource=pay)
    if variant != "discount":
        gw.request_profitsharing = lambda **kw: pytest.fail("unexpected dispatch")
    assert split(order,replace(cfg,base=replace(cfg.base,wxpay_mchid="different")) if variant=="merchant" else cfg)==expected


def test_cumulative_successful_partial_refunds(order):
    pg,gw,cfg,clock,buyer,obj,pay = order
    confirm_payment_from_wx_payload(pg,cfg,clock,resource=pay)
    for amount in (400,600):
        ap=submit_after_sales_appeal(pg,clock,order_out_trade_no=obj["out_trade_no"],appellant_user_id=buyer["id"],reason_code="REFUND",reason_detail="人工核准")
        ref=review_appeal_and_decide(pg,gw,cfg,clock,appeal_no=ap["appeal_no"],reviewer_id="fixture",decision="APPROVE_REFUND", refund_basis="CONTRACTUAL", reason="原单售后凭据已核对",approved_refund_fen=amount,resolution_note="fixture")["refund"]
        res=handle_refund_notify_resource(pg,cfg,clock,resource=dict(mchid=cfg.wxpay_mchid,out_trade_no=obj["out_trade_no"],transaction_id=pay["transaction_id"],out_refund_no=ref["out_refund_no"],refund_id="fixture"+ref["out_refund_no"],refund_status="SUCCESS",amount=dict(total=1000,refund=amount)))
        assert res["outcome"]=="SUCCESS"
    with pg.transaction() as c:
        r=c.execute(ORDER_BASE,{"asof":clock.now_utc()}).fetchone()
        assert (r["payment"],r["refund_fen"],r["expected_fen"],r["payout"])==("REFUNDED",1000,0,"CANCELLED")


def test_unsigned_payout_not_in_unpaid_summary(order):
    pg,gw,cfg,clock,buyer,obj,pay = order
    for state in ("UNPAID","CLOSED"):
        if state=="CLOSED":
            confirm_payment_from_wx_payload(pg,cfg,clock,resource={**pay,"trade_state":"CLOSED"})
        with pg.transaction() as c:
            r=c.execute(ORDER_BASE,{"asof":clock.now_utc()}).fetchone()
            assert (r["payment"],r["payout"],r["expected_fen"])==(state,"NONE",0)


@pytest.mark.parametrize("mismatch",[False,True])
def test_split_requires_stable_channel_order_id(order,mismatch):
    pg,gw,cfg,clock,buyer,obj,pay=order
    confirm_payment_from_wx_payload(pg,cfg,clock,resource=pay)
    original=gw.request_profitsharing
    def response(**kw):
        res=original(**kw)
        if not mismatch: res.data.pop("order_id")
        return res
    gw.request_profitsharing=response
    if mismatch:
        with pg.transaction() as c:
            c.execute("UPDATE profit_sharing_intents SET wx_order_id='prior-id'")
    split(order)
    with pg.transaction() as c:
        r=c.execute("SELECT status,wx_order_id FROM profit_sharing_intents").fetchone()
        assert r["status"]=="MANUAL_REVIEW"
        assert (r["wx_order_id"] or "")==("prior-id" if mismatch else "")


def test_hold_release_queries_original_split_only(order):
    from fastapi import HTTPException
    pg,gw,cfg,clock,buyer,obj,pay=order
    confirm_payment_from_wx_payload(pg,cfg,clock,resource=pay)
    calls=[]
    def transient(**kw):
        calls.append(kw["out_order_no"])
        return PayResult(503,"{}",{})
    gw.request_profitsharing=transient
    split(order)
    ap=submit_after_sales_appeal(pg,clock,order_out_trade_no=obj["out_trade_no"],
        appellant_user_id=buyer["id"],reason_code="REFUND",reason_detail="synthetic")
    gw.query_profitsharing=lambda **kw: PayResult(404,"{}",{"code":"RESOURCE_NOT_EXISTS"})
    split(order)
    with pytest.raises(HTTPException) as exc:
        review_appeal_and_decide(pg,gw,cfg,clock,appeal_no=ap["appeal_no"],reviewer_id="fixture",
            decision="APPROVE_REFUND", refund_basis="CONTRACTUAL", reason="原单售后凭据已核对",approved_refund_fen=1000,resolution_note="fixture")
    assert exc.value.status_code==409
    review_appeal_and_decide(pg,gw,cfg,clock,appeal_no=ap["appeal_no"],reviewer_id="fixture",decision="REJECT",resolution_note="fixture")
    split(order)
    assert len(calls)==1
    with pg.transaction() as c:
        job=c.execute("SELECT status,payload_json FROM background_jobs WHERE job_type='PROFIT_SHARE'").fetchone()
        assert job["payload_json"]["reconcile_dispatched_hold"] is True
        assert job["status"] not in {"PAUSED","SUCCEEDED"}


def test_wrong_future_time_is_not_validated_just_by_waiting(order):
    pg,gw,cfg,clock,buyer,obj,pay=order
    wrong={**pay,"success_time":(START+timedelta(days=1)).isoformat()}
    for _ in range(2):
        assert confirm_payment_from_wx_payload(pg,cfg,clock,resource=wrong)["pay_status"]=="ANOMALY_REVIEW"
        with pg.transaction() as c:
            row=c.execute("select channel_payment_verified,channel_reported_paid_at,paid_at from orders").fetchone()
            assert row["channel_payment_verified"] and row["channel_reported_paid_at"]==START+timedelta(days=1) and row["paid_at"] is None
        clock.advance(seconds=86401)
    confirm_payment_from_wx_payload(pg,cfg,clock,resource=pay,source="QUERY")
    with pg.transaction() as c:
        assert c.execute("SELECT paid_at FROM orders").fetchone()["paid_at"]==START
        assert not c.execute("select id from experiences").fetchone()


@pytest.mark.parametrize("late",["none","before","after"])
def test_manual_followup_requires_fresh_closed_proof_and_real_voucher(order,late):
    from fastapi import HTTPException
    from app.hope.profit_sharing import authorize_closed_refund_followup,complete_manual_offline_refund
    pg,gw,cfg,clock,buyer,obj,pay=order
    confirm_payment_from_wx_payload(pg,cfg,clock,resource=pay)
    ap=submit_after_sales_appeal(pg,clock,order_out_trade_no=obj["out_trade_no"],appellant_user_id=buyer["id"],reason_code="REFUND",reason_detail="核对")
    ref=review_appeal_and_decide(pg,gw,cfg,clock,appeal_no=ap["appeal_no"],reviewer_id="fixture",decision="APPROVE_REFUND", refund_basis="CONTRACTUAL", reason="原单售后凭据已核对",approved_refund_fen=1000,resolution_note="fixture")["refund"]["out_refund_no"]
    closed=dict(mchid=cfg.wxpay_mchid,out_trade_no=obj["out_trade_no"],transaction_id=pay["transaction_id"],out_refund_no=ref,refund_id="fixture-R1",status="CLOSED",amount=dict(currency="CNY",total=1000,refund=1000))
    handle_refund_notify_resource(pg,cfg,clock,resource={**closed,"refund_status":"CLOSED"})
    auth=lambda: authorize_closed_refund_followup(pg,gw,cfg,clock,out_refund_no=ref,operator_id="fixture")
    gw.query_refund=lambda **kw: PayResult(200,"{}",{**closed,"refund_id":"other"})
    with pytest.raises(HTTPException): auth()
    gw.query_refund=lambda **kw: PayResult(200,"{}",closed)
    assert auth()["outcome"]=="MANUAL_CHANNEL_REQUIRED" and auth()["outcome"]=="MANUAL_CHANNEL_REQUIRED"
    with pg.transaction() as c:
        assert c.execute("select status from after_sales_appeals").fetchone()["status"]=="MANUAL_CHANNEL_REQUIRED"
        assert c.execute("select count(*) n from refunds").fetchone()["n"]==1
    record=lambda: complete_manual_offline_refund(pg,clock,out_refund_no=ref,actual_refund_fen=1000,manual_voucher="fixture-receipt-R1",operator_id="fixture",cfg=cfg)
    success=lambda: handle_refund_notify_resource(pg,cfg,clock,resource={**closed,"refund_status":"SUCCESS","success_time":clock.now_utc().isoformat()})
    if late=="before":
        success()
        with pytest.raises(HTTPException): record()
        with pg.transaction() as c:
            assert c.execute('select status,manual_voucher from refunds').fetchone()["status"]=="SUCCESS"
        return
    assert record()["status"]=="MANUAL_COMPLETED" and record()["status"]=="MANUAL_COMPLETED"
    if late=="after":
        success();success()
        from app.hope.admin import get_cash_flow
        actual=get_cash_flow(pg,clock=clock)
        assert actual["summary"]["refund"]=={"count":1,"amount_fen":1000}
        assert any(x["event_id"]=="refund-wx:"+ref and x["external_id"]=="fixture-R1" for x in actual["events"])
        assert get_cash_flow(pg,clock=clock,undated=True)["summary"]["refund"]["amount_fen"]==1000
        with pg.transaction() as c:
            r=c.execute("select * from refunds").fetchone()
            assert (r["actual_refund_fen"],r["manual_voucher"],r["overlapping_wx_refund_fen"],r["channel"])==(1000,"fixture-receipt-R1",1000,"WECHAT_API")
            assert c.execute("select count(*) n from audit_events where event_type='OVERLAPPING_CHANNEL_REFUND'").fetchone()["n"]==1
    with pg.transaction() as c:
        assert c.execute("select status from after_sales_appeals").fetchone()["status"]=="COMPLETED"
        assert c.execute("select pay_status from orders").fetchone()["pay_status"]=="REFUNDED"


def test_missing_receipt_recovers_only_on_matching_original_query(order):
    from app.hope.orders import verify_legacy_paid_order
    from fastapi import HTTPException
    pg,gw,cfg,clock,buyer,obj,pay=order
    no_payer={**pay,"amount":{k:v for k,v in pay["amount"].items() if k!="payer_total"}}
    confirm_payment_from_wx_payload(pg,cfg,clock,resource=no_payer)
    assert split(order)=="MANUAL_REVIEW"
    verify=lambda:verify_legacy_paid_order(pg,gw,cfg,clock,out_trade_no=obj["out_trade_no"],operator_id="fixture")
    gw.query_order=lambda **kw:PayResult(200,"{}",{**pay,"transaction_id":"another"})
    with pytest.raises(HTTPException):verify()
    gw.query_order=lambda **kw:PayResult(200,"{}",pay)
    assert verify()["status"]=="VERIFIED_ORIGINAL" and verify()["status"]=="ALREADY_VERIFIED"
    assert split(order)=="SUCCESS"


def test_conflicting_later_split_does_not_replace_paid_commission(order):
    from app.hope.profit_sharing import recheck_original_split
    pg,gw,cfg,clock,buyer,obj,pay=order
    confirm_payment_from_wx_payload(pg,cfg,clock,resource=pay)
    assert split(order)=="SUCCESS"
    original=gw.query_profitsharing
    def conflicting(**kw):
        data=original(**kw)
        data.data["order_id"]="other-id"
        return data
    gw.query_profitsharing=conflicting
    recheck_original_split(pg,gw,cfg,clock,out_trade_no=obj["out_trade_no"],operator_id="fixture")
    with pg.transaction() as c:
        r=c.execute("SELECT status,wx_order_id FROM profit_sharing_intents").fetchone()
        assert r["status"]=="SUCCESS" and r["wx_order_id"]!="other-id"
        assert c.execute("SELECT count(*) n FROM audit_events WHERE event_type='SPLIT_TERMINAL_ID_CONFLICT'").fetchone()["n"]==1
