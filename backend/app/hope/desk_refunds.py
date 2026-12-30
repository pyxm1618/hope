"""Operator refunds go through the original approval, ledger and worker."""
import json
from datetime import timedelta
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, Field

from .profit_sharing import (
    check_refund_replay, refund_terms, review_appeal_and_decide, validate_refund_review,
)


class RefundDecision(BaseModel, extra="forbid"):
    request_id: UUID
    approved_fen: int = Field(strict=True, gt=0, le=100000000)
    remaining_fen: int = Field(strict=True, gt=0)
    appeal_no: str = Field(default="", max_length=80)
    split_state: str = Field(max_length=64)
    refund_basis: str = Field(default="", max_length=32)
    reason: str = Field(min_length=1, max_length=300)
    customer_note: str = Field(default="", max_length=300)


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
            check_refund_replay(conn, order_no, prior, req.approved_fen, req.refund_basis,
                                note, public, prior["resolution_note"])
            if (prior["internal_reason"] != note
                    or prior["resolution_note"] != public):
                raise HTTPException(409,"原退款已受理，金额或原因已变化，请查看原单")
            return dict(refund_no=prior["out_refund_no"],status=prior["status"],repeated=True)
        terms=refund_terms(conn,order,intent,cfg,gateway)
        validate_refund_review(terms, req.appeal_no, (req.split_state, req.remaining_fen), req.approved_fen)
        if req.approved_fen>terms["remaining_fen"]:
            raise HTTPException(422,f"本单最多可退 ¥{terms['remaining_fen']/100:.2f}")
        if not req.appeal_no:
            # The buyer is the beneficiary. Distinguish an operator decision from a customer complaint.
            conn.execute("""INSERT INTO after_sales_appeals(appeal_no,order_id,appellant_user_id,reason_code,
                reason_detail,exceeds_365_days,created_at,updated_at)
                VALUES (%s,%s,%s,'OPERATOR_REFUND',%s,%s,%s,%s)""",
                (claim,order["id"],order["buyer_user_id"],public,now-order["paid_at"]>timedelta(days=365),now,now))
        decision=review_appeal_and_decide(pg,gateway,cfg,clock,appeal_no=claim,reviewer_id=actor,
            decision="APPROVE_REFUND",approved_refund_fen=req.approved_fen,refund_basis=req.refund_basis,
            reason=note,resolution_note=public,existing_conn=conn)
        refund=decision["refund"]
        conn.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,reason,metadata_json,created_at)
           VALUES('ADMIN',%s,'OPERATOR_REFUND_APPROVED','ORDER',%s,%s,%s::jsonb,%s)""",
           (actor,order_no,note,json.dumps(dict(appeal=claim,refund=refund["out_refund_no"],amount_fen=req.approved_fen)),now))
        return dict(refund_no=refund["out_refund_no"],status=refund["status"],channel=refund["channel"],repeated=False)
