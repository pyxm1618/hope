"""Operator refunds go through the original approval, ledger and worker."""
import json
from datetime import timedelta
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, Field

from .profit_sharing import (
    OPEN_APPEAL_STATUSES, _compute_committed_refund_fen, _has_open_refund,
    _require_original_paid_order, _unfreeze_pending, review_appeal_and_decide,
)


class RefundDecision(BaseModel, extra="forbid"):
    request_id: UUID
    approved_fen: int = Field(strict=True, gt=0, le=100000000)
    remaining_fen: int = Field(strict=True, gt=0)
    appeal_no: str = Field(default="", max_length=80)
    split_state: str = Field(max_length=64)
    reason: str = Field(min_length=1, max_length=300)
    customer_note: str = Field(default="", max_length=300)


def _undispatched_cap_hold(conn, order, intent, reserved):
    """Only verified prior refunds can explain a reduced commission cap."""
    if not (intent and intent["status"]=="MANUAL_REVIEW" and not intent["request_dispatched"]
            and intent["last_error"] in {"PARTIAL_REFUND_REMAINING_BELOW_CAP","PARTIAL_REFUND_CAP_INSUFFICIENT"}
            and not any(intent.get(k) for k in ("receiver_success_at","wx_order_id","wx_detail_id",
                                               "unfreeze_out_order_no","unfreeze_executed"))
            and 0 < reserved < order["amount_fen"]):
        return False
    settled=conn.execute("""SELECT coalesce(sum(actual_refund_fen),0) AS total FROM refunds
        WHERE order_id=%s AND ((status='SUCCESS' AND attribution_verified_at IS NOT NULL)
            OR (status='MANUAL_COMPLETED' AND succeeded_at IS NOT NULL))""",(order["id"],)).fetchone()
    return settled["total"]==reserved


def refund_terms(conn, order, intent, cfg, gateway):
    reserved = _compute_committed_refund_fen(conn, order["id"])
    open_claim = conn.execute("""SELECT appeal_no,status,reason_code,reason_detail FROM after_sales_appeals
          WHERE order_id=%s AND status=ANY(%s) ORDER BY id DESC LIMIT 1""",
          (order["id"],list(OPEN_APPEAL_STATUSES))).fetchone()
    split_state = intent["status"] if intent else "NONE"
    terms = dict(remaining_fen=max(0,order["amount_fen"]-reserved), reserved_fen=reserved,
                 split_state=split_state, appeal=open_claim, blocked="", remainder_only=False)
    try:
        _require_original_paid_order(order, cfg, gateway)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        terms["blocked"] = exc.detail
        return terms
    if order["pay_status"] not in ("PAID", "REFUNDED", "ANOMALY_REVIEW"):
        terms["blocked"]="尚无可退款的付款记录"
    elif order["payer_total_fen"] is None or order["payer_total_fen"] != order["amount_fen"]:
        terms["blocked"]="实付金额缺失或与订单金额不一致，请核实原交易及优惠"
    elif _has_open_refund(conn, order["id"]) or (open_claim and open_claim["status"] not in ("SUBMITTED","UNDER_REVIEW")):
        terms["blocked"]="已有退款待确认，请查看原退款进度"
    elif conn.execute("SELECT 1 FROM refunds WHERE order_id=%s AND overlapping_wx_seen_at IS NOT NULL",
                      (order["id"],)).fetchone():
        terms["blocked"]="检测到多渠道退款，请先处理资金差异"
    elif not terms["remaining_fen"]:
        terms["blocked"]="已无剩余可退金额"
    elif _unfreeze_pending(intent):
        terms["blocked"]="剩余资金解冻待核实，请先核对原单"
    elif _undispatched_cap_hold(conn,order,intent,reserved):
        terms["remainder_only"]=True
    elif intent and split_state not in ("SUCCESS","CANCELLED","UNFROZEN") and (
            intent["request_dispatched"] or split_state in ("PROCESSING","MANUAL_REVIEW","FAILED")):
        terms["blocked"]="分账仍在进行或结果未确认，请先核对原分账"
    return terms


def read_original(conn, cfg, order_no, *, lock=False):
    suffix = " FOR UPDATE" if lock else ""
    order=conn.execute("""SELECT * FROM orders WHERE out_trade_no=%s AND payment_appid=%s
                          AND payment_mchid=%s""" + suffix,(order_no,cfg.wx_appid,cfg.wxpay_mchid)).fetchone()
    if not order:
        raise HTTPException(404,"未找到本商户的原订单")
    intent=conn.execute("SELECT * FROM profit_sharing_intents WHERE order_id=%s"+suffix,(order["id"],)).fetchone()
    return order,intent


def approve(pg, cfg, clock, gateway, order_no, req, actor):
    note=req.reason.strip()
    public=req.customer_note.strip()
    if not note:
        raise HTTPException(422,"请填写退款原因")
    now=clock.now_utc()
    with pg.transaction("api") as conn:
        order,intent=read_original(conn,cfg,order_no,lock=True)
        # The public order and request identify retries even after a partial refund succeeds.
        claim=req.appeal_no or "OP"+req.request_id.hex.upper()
        prior=conn.execute("""SELECT r.out_refund_no,r.requested_fen,r.status,a.resolution_note,
                (SELECT e.reason FROM audit_events e WHERE e.event_type='OPERATOR_REFUND_APPROVED'
                    AND e.resource_type='ORDER' AND e.resource_id=%s AND e.metadata_json->>'refund'=r.out_refund_no
                    ORDER BY e.id DESC LIMIT 1) AS internal_reason
              FROM after_sales_appeals a LEFT JOIN refunds r ON a.id=r.appeal_id
              WHERE a.appeal_no=%s AND a.order_id=%s""",(order_no,claim,order["id"])).fetchone()
        if prior and prior["out_refund_no"]:
            if (prior["requested_fen"] != req.approved_fen or prior["internal_reason"] != note
                    or prior["resolution_note"] != public):
                raise HTTPException(409,"原退款已受理，金额或原因已变化，请查看原单")
            return dict(refund_no=prior["out_refund_no"],status=prior["status"],repeated=True)
        terms=refund_terms(conn,order,intent,cfg,gateway)
        if terms["blocked"]:
            raise HTTPException(409,terms["blocked"])
        if (terms["appeal"] or {}).get("appeal_no","") != req.appeal_no:
            raise HTTPException(409,"售后申请已变化，请刷新原单后核对")
        if terms["remaining_fen"]!=req.remaining_fen or terms["split_state"]!=req.split_state:
            raise HTTPException(409,"可退金额或分账状态已变化，请重新核对原单")
        if terms["remainder_only"] and req.approved_fen!=terms["remaining_fen"]:
            raise HTTPException(409,"分佣额度不足，只能退清本单剩余金额")
        if req.approved_fen>terms["remaining_fen"]:
            raise HTTPException(422,f"本单最多可退 ¥{terms['remaining_fen']/100:.2f}")
        if not req.appeal_no:
            # The buyer is the beneficiary. Distinguish an operator decision from a customer complaint.
            conn.execute("""INSERT INTO after_sales_appeals(appeal_no,order_id,appellant_user_id,reason_code,
                reason_detail,exceeds_365_days,created_at,updated_at)
                VALUES (%s,%s,%s,'OPERATOR_REFUND',%s,%s,%s,%s)""",
                (claim,order["id"],order["buyer_user_id"],public,now-order["paid_at"]>timedelta(days=365),now,now))
        decision=review_appeal_and_decide(pg,gateway,cfg,clock,appeal_no=claim,reviewer_id=actor,
            decision="APPROVE_REFUND",approved_refund_fen=req.approved_fen,resolution_note=public,existing_conn=conn)
        refund=decision["refund"]
        conn.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,reason,metadata_json,created_at)
           VALUES('ADMIN',%s,'OPERATOR_REFUND_APPROVED','ORDER',%s,%s,%s::jsonb,%s)""",
           (actor,order_no,note,json.dumps(dict(appeal=claim,refund=refund["out_refund_no"],amount_fen=req.approved_fen)),now))
        return dict(refund_no=refund["out_refund_no"],status=refund["status"],channel=refund["channel"],repeated=False)
