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
        ref=review_appeal_and_decide(pg,gw,cfg,clock,appeal_no=ap["appeal_no"],reviewer_id="fixture",decision="APPROVE_REFUND",approved_refund_fen=amount,resolution_note="fixture")["refund"]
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
            decision="APPROVE_REFUND",approved_refund_fen=1000,resolution_note="fixture")
    assert exc.value.status_code==409
    review_appeal_and_decide(pg,gw,cfg,clock,appeal_no=ap["appeal_no"],reviewer_id="fixture",decision="REJECT",resolution_note="fixture")
    split(order)
    assert len(calls)==1
    with pg.transaction() as c:
        job=c.execute("SELECT status,payload_json FROM background_jobs WHERE job_type='PROFIT_SHARE'").fetchone()
        assert job["payload_json"]["reconcile_dispatched_hold"] is True
        assert job["status"] not in {"PAUSED","SUCCEEDED"}
