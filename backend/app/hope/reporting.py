"""Read-only operational reports; no external accounting calls."""
from __future__ import annotations

import csv
import io
import json
from uuid import UUID, uuid4
from datetime import date, datetime, time, timedelta
from typing import Any, Literal

from fastapi.encoders import jsonable_encoder
from psycopg import DatabaseError
from psycopg.types.json import Jsonb

from fastapi import Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from .clock import BJ_TZ, Clock
from .code_inventory_facts import PAUSED_CODE_SQL, sellable_code_sql
from .pg import PgDatabase

NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
VIEWS = Literal["orders", "funds", "codes", "vendors"]
MAX_EXPORT = 20000
PAGE_SIZE = 50


class ReportQuery(BaseModel):
    start: date | None = None
    end: date | None = None
    from_time: datetime | None = None
    to_time: datetime | None = None
    batch: str | None = Field(default=None,max_length=60)
    batch_id: int | None = Field(default=None, ge=1)
    vendor_id: int | None = Field(default=None, ge=1)
    code: str | None = Field(default=None,max_length=64)
    source: Literal["DIRECT_SCAN","ORGANIC","SHARE","RENEWAL"] | None = None
    seats: int | None = Field(default=None, ge=2, le=6)
    payment: Literal["UNPAID","PAID","CLOSED","REFUNDED","ANOMALY_REVIEW"] | None = None
    payout: Literal["PROCESSING","VERIFY","SETTLED","CANCELLED","NONE"] | None = None
    event: Literal["PAYMENT","SPLIT","REFUND"] | None = None
    search: str | None = Field(default=None,max_length=128)
    simple: bool = False
    all_dates: bool = False
    stall: str | None = Field(default=None, max_length=80)
    undated: bool = False
    crossday: bool = False
    sort: Literal["recent","paid_count","gross","verify"] = "recent"


ORDER_FULFILLMENT_VERIFIED = """(o.pay_status IN ('PAID','REFUNDED') OR (o.pay_status='ANOMALY_REVIEW' AND EXISTS(
        SELECT 1 FROM experiences e WHERE e.order_id=o.id AND e.paid_at=o.paid_at)))"""
ORDER_CASH_ONLY = """(o.channel_payment_verified AND NOT EXISTS(
        SELECT 1 FROM experiences e WHERE e.order_id=o.id))"""
ORDER_VENDOR_CONTEXT = """(o.entry_source='DIRECT_SCAN' AND o.profit_sharing_enabled
        AND NOT o.promo_entitlement_detached AND o.buyer_openid<>o.distributor_openid)"""
ORDER_VENDOR_ATTRIBUTABLE = f"({ORDER_VENDOR_CONTEXT} AND {ORDER_FULFILLMENT_VERIFIED} AND NOT {ORDER_CASH_ONLY})"


def _order_base(paid_verified_sql: str) -> str:
    return f"""
    SELECT o.id,o.out_trade_no AS order_no,o.payment_channel AS channel,o.transaction_id,
      o.distributor_id AS vendor_id, COALESCE(p.batch_name,'') AS batch,
      p.inventory_batch_id AS batch_id, o.promo_code AS code,
      o.vendor_case_ref::text AS case_ref,
      o.entry_source AS source,o.seat_count AS seats,o.pay_status AS payment,o.anomaly_reason,
      CASE WHEN o.historical_payment_clock_review THEN NULL ELSE o.paid_at END AS paid_at,o.created_at, o.first_confirmed_at,
      o.amount_fen,o.payer_total_fen AS customer_fen,s.out_order_no AS split_no,
      s.wx_detail_id AS receiver_detail_no,s.channel_event_at AS split_at,s.receiver_success_at,
      s.status AS raw_split_status,s.amount_fen AS actual_split_raw,s.unfreeze_executed,
      o.channel_payment_verified,
      o.absorbed_commission_fen AS absorbed_fen,
      {paid_verified_sql} AS paid_verified,
      {ORDER_CASH_ONLY} AS cash_only, o.promo_entitlement_detached,
      {ORDER_VENDOR_CONTEXT} AS vendor_promo_context,
      {ORDER_VENDOR_ATTRIBUTABLE} AS vendor_attributable,
      CASE WHEN o.commission_fen=0 THEN 'NONE'
           WHEN s.status='SUCCESS' THEN 'SETTLED'
           WHEN r.has_overlap THEN 'VERIFY'
           WHEN NOT ({paid_verified_sql}) AND o.pay_status IN ('UNPAID','CLOSED') THEN 'NONE'
           WHEN s.status IN ('CANCELLED','UNFROZEN') AND s.receiver_success_at IS NULL AND COALESCE(r.settled_full_fen,0)>=o.amount_fen THEN 'CANCELLED'
           WHEN s.status='CANCELLED' THEN 'VERIFY'
           WHEN o.pay_status='ANOMALY_REVIEW' OR s.status IN ('FAILED','MANUAL_REVIEW','PAUSED','UNFROZEN','UNFREEZING') THEN 'VERIFY'
           ELSE 'PROCESSING' END AS payout,
      CASE WHEN NOT ({paid_verified_sql}) AND o.pay_status IN ('UNPAID','CLOSED') AND s.status IS DISTINCT FROM 'SUCCESS' THEN 0
        WHEN {ORDER_CASH_ONLY} THEN 0
        WHEN r.has_overlap AND s.receiver_success_at IS NULL THEN 0
        WHEN s.status IN ('CANCELLED','UNFROZEN') AND s.receiver_success_at IS NULL AND COALESCE(r.settled_full_fen,0)>=o.amount_fen THEN 0 ELSE o.commission_fen END AS expected_fen,
      o.commission_fen AS quoted_commission_fen, COALESCE(r.refund_fen,0) AS refund_fen
    FROM orders o LEFT JOIN promo_codes p ON p.code=o.promo_code
    LEFT JOIN profit_sharing_intents s ON s.order_id=o.id
    LEFT JOIN LATERAL (
      SELECT bool_or(overlapping_wx_seen_at<=%(asof)s) AS has_overlap,
          sum(actual_refund_fen+CASE WHEN overlapping_wx_seen_at<=%(asof)s THEN overlapping_wx_refund_fen ELSE 0 END) AS refund_fen,
          sum(actual_refund_fen) FILTER (WHERE status IN ('SUCCESS','MANUAL_COMPLETED')) AS settled_full_fen FROM refunds
      WHERE order_id=o.id AND ((attribution_verified_at <= %(asof)s AND
          (status='SUCCESS' OR (status='SHORT_REFUND_REVIEW' AND channel_event_at IS NOT NULL)))
          OR (status='MANUAL_COMPLETED' AND succeeded_at<=%(asof)s))
    ) r ON TRUE
    WHERE o.created_at <= %(asof)s
"""

ORDER_CONFIRMED_CASH = f"(o.channel_payment_verified OR {ORDER_FULFILLMENT_VERIFIED})"
ORDER_BASE = _order_base(ORDER_CONFIRMED_CASH)
# A channel payment with an unknown date remains searchable but cannot be
# recognized in a sales period, including an unbounded one.
DESK_ORDER_BASE = _order_base("""(o.channel_payment_verified AND o.paid_at<=%(asof)s
    AND o.first_confirmed_at<=%(asof)s AND NOT o.historical_payment_clock_review) IS TRUE""")
DESK_ORDER_BASE += " AND o.payment_mchid=%(mch)s AND o.payment_appid=%(app)s"
REVIEW_AMOUNT_SQL = """coalesce(sum(amount_fen) FILTER(WHERE NOT paid_verified
    AND (channel_payment_verified OR payment IN ('PAID','REFUNDED','ANOMALY_REVIEW'))),0) AS review_fen"""
ORDER_VENDOR_BASE = _order_base(f"({ORDER_FULFILLMENT_VERIFIED} AND NOT {ORDER_CASH_ONLY})")


FUNDS_ROWS = """
    SELECT 'PAYMENT' AS event_type,'P:'||order_no AS row_id,'P:'||case_ref AS vendor_row_id,case_ref,order_no,source,batch,code,vendor_id,
      paid_at AS moment,transaction_id AS external_no,amount_fen,customer_fen
    FROM scoped WHERE paid_verified AND first_confirmed_at<=%(asof)s
    UNION ALL
    SELECT 'SPLIT','S:'||split_no,'S:'||case_ref,case_ref,order_no,source,batch,code,vendor_id,
      split_at,receiver_detail_no,expected_fen,NULL::integer
    FROM scoped WHERE payout='SETTLED' AND receiver_success_at<=%(asof)s
    UNION ALL
    SELECT 'REFUND','R:'||r.out_refund_no,'R:'||o.case_ref||':'||r.id,o.case_ref,o.order_no,o.source,o.batch,o.code,o.vendor_id,
      r.channel_event_at,CASE WHEN r.status!='MANUAL_COMPLETED' THEN NULLIF(r.wx_refund_id,'') END,r.actual_refund_fen,r.channel_customer_refund_fen
    FROM scoped o JOIN refunds r ON r.order_id=o.id WHERE r.actual_refund_fen>0 AND
    ((r.status IN ('SUCCESS','SHORT_REFUND_REVIEW') AND r.attribution_verified_at<=%(asof)s
      AND (r.status='SUCCESS' OR r.channel_event_at IS NOT NULL))
     OR (r.status='MANUAL_COMPLETED' AND r.succeeded_at<=%(asof)s))
    UNION ALL
    SELECT 'REFUND','RW:'||r.out_refund_no,'RW:'||o.case_ref||':'||r.id,o.case_ref,o.order_no,o.source,o.batch,o.code,o.vendor_id,
       r.overlapping_wx_event_at,r.wx_refund_id,r.overlapping_wx_refund_fen,r.overlapping_wx_customer_fen
    FROM scoped o JOIN refunds r ON r.order_id=o.id WHERE r.overlapping_wx_seen_at<=%(asof)s
"""


def _bound(q: ReportQuery, clock: Clock) -> dict[str, Any]:
    now = clock.now_utc()
    last = q.end or now.astimezone(BJ_TZ).date()
    first = q.start or last
    if first > last or last-first > timedelta(days=365) or last >= date.max:
        raise HTTPException(422,"日期区间无效，最多 366 天")
    lower,upper=datetime.combine(first,time.min,tzinfo=BJ_TZ),datetime.combine(last+timedelta(days=1),time.min,tzinfo=BJ_TZ)
    if q.from_time is not None or q.to_time is not None:
        if q.from_time is None or q.to_time is None or q.start is not None or q.end is not None:
            raise HTTPException(422,"须同时提供起止时刻，且不可混用日期筛选")
        lower=q.from_time.replace(tzinfo=BJ_TZ) if q.from_time.tzinfo is None else q.from_time.astimezone(BJ_TZ)
        upper=q.to_time.replace(tzinfo=BJ_TZ) if q.to_time.tzinfo is None else q.to_time.astimezone(BJ_TZ)
        if lower>=upper or upper-lower>timedelta(days=366):
            raise HTTPException(422,"起止时刻无效，最多 366 天")
    return {"from":lower, "until":upper, "asof":now}


def _scope(q: ReportQuery, params: dict, conn, user) -> str:
    if user is not None:
        row=conn.execute("SELECT id FROM distributors WHERE openid=%s AND identity_verified",
                         (str(user["openid"]),)).fetchone()
        if not row:
            raise HTTPException(403,"没有已核验的摊主身份")
        if q.vendor_id is not None and q.vendor_id != row["id"]:
            raise HTTPException(403,"只能查询自己的经营数据")
        params["vendor_id"]=row["id"]
    # Existing owned anomaly case references can remain visible to a seller,
    # but an entitlement detached from an earlier checkout is not their sale.
    parts = ["b.vendor_promo_context"] if user is not None else []
    for name in ("batch","batch_id","vendor_id","code","source","seats","payment","payout"):
        value = params.get(name,getattr(q,name))
        if value is not None:
            params[name] = value
            parts.append(f"b.{name} = %({name})s")
    if q.stall:
        params["stall"]=q.stall.strip()
        parts.append("""(b.vendor_id::text=%(stall)s OR EXISTS (
          SELECT 1 FROM promo_codes pc LEFT JOIN distributors dist ON dist.id=b.vendor_id
          WHERE pc.code=b.code AND (pc.label=%(stall)s OR
            strpos(lower(pc.delivery_note),lower(%(stall)s))>0 OR
            strpos(lower(dist.display_name),lower(%(stall)s))>0)))""")
    if q.search:
        params["search"]=q.search
        parts.append("b.case_ref=%(search)s" if user is not None else """(b.case_ref=%(search)s OR b.order_no=%(search)s OR b.transaction_id=%(search)s OR b.split_no=%(search)s
              OR b.receiver_detail_no=%(search)s OR EXISTS(SELECT 1 FROM refunds x
                  WHERE x.order_id=b.id AND %(search)s IN (x.out_refund_no,x.wx_refund_id)))""")
    return " AND ".join(parts) or "TRUE"


CODE_SCOPE = {
    "batch": "p.batch_name", "batch_id": "p.inventory_batch_id",
    "vendor_id": "p.distributor_id", "code": "p.code",
}


def _code_predicate(p):
    return " AND ".join(f"{col}=%({name})s" for name,col in CODE_SCOPE.items() if name in p) or "TRUE"


CODES_ROWS = """
    SELECT 'C:'||p.code AS row_id,p.code,p.label,p.batch_name AS batch,
      p.inventory_batch_id AS batch_id,p.distributor_id AS vendor_id,d.display_name AS vendor_name,
      p.delivered_at AS delivered_at,p.bound_at,p.created_at AS moment,
      p.delivery_note,COALESCE(cb.location,'') AS store_location,
      CASE WHEN p.status='DISABLED' THEN 'REVOKED'
           WHEN p.paused_at IS NOT NULL THEN 'PAUSED'
           WHEN p.expires_at<=%(asof)s THEN 'EXPIRED'
           ELSE p.status END AS code_status,
      v.visits,v.visitors,v.converted_visits,o.paid_count,o.gross_fen,o.expected_fen,o.settled_fen,o.processing_fen,o.verify_fen
    FROM promo_codes p LEFT JOIN distributors d ON d.id=p.distributor_id
    LEFT JOIN code_batches cb ON cb.id=p.inventory_batch_id
    CROSS JOIN LATERAL (
       SELECT count(*) AS visits,count(DISTINCT e.buyer_user_id) AS visitors,
          count(*) FILTER (WHERE EXISTS (
              SELECT 1 FROM orders t JOIN experiences x ON x.order_id=t.id
              WHERE t.promo_entitlement_id=e.id AND t.entry_source='DIRECT_SCAN'
              AND t.profit_sharing_enabled AND t.first_confirmed_at<=%(asof)s
          )) AS converted_visits
       FROM promo_entitlements e WHERE e.promo_code_id=p.id AND e.buyer_openid<>e.distributor_openid
            AND e.created_at >= %(from)s AND e.created_at < %(until)s AND e.created_at<=%(asof)s
    ) v
    CROSS JOIN LATERAL (
       SELECT count(*) AS paid_count,COALESCE(sum(x.amount_fen),0) AS gross_fen,COALESCE(sum(x.expected_fen),0) AS expected_fen,
          COALESCE(sum(x.expected_fen) FILTER(WHERE x.payout='SETTLED'),0) AS settled_fen,
          COALESCE(sum(x.expected_fen) FILTER(WHERE x.payout='PROCESSING'),0) AS processing_fen,
          COALESCE(sum(x.expected_fen) FILTER(WHERE x.payout='VERIFY'),0) AS verify_fen
       FROM scoped x WHERE x.code=p.code AND x.paid_verified AND x.vendor_attributable
          AND x.first_confirmed_at<=%(asof)s
            AND x.paid_at >= %(from)s AND x.paid_at < %(until)s
    ) o
    WHERE p.created_at<=%(asof)s AND
"""


def _promotion_totals(conn, p, q):
    """Visit cohort date differs from payment date; active order filters don't erase visits."""
    vendor_filter = _code_predicate(p)
    scans = conn.execute("""
       SELECT count(*) AS visits,count(DISTINCT e.buyer_user_id) AS visitors,
          count(*) FILTER (WHERE EXISTS (
              SELECT 1 FROM orders o JOIN experiences x ON x.order_id=o.id
              WHERE o.promo_entitlement_id=e.id AND o.entry_source='DIRECT_SCAN'
                AND o.profit_sharing_enabled AND o.first_confirmed_at <= %(asof)s
          )) AS converted_visits
       FROM promo_entitlements e JOIN promo_codes p ON p.id=e.promo_code_id
       WHERE e.created_at>=%(from)s AND e.created_at<%(until)s AND e.created_at<=%(asof)s
          AND e.buyer_openid<>e.distributor_openid AND """+vendor_filter,p).fetchone()
    codes = conn.execute("""
       SELECT count(*) AS generated,
          count(*) FILTER(WHERE p.bound_at<=%(asof)s) AS historically_bound,
          count(*) FILTER(WHERE p.delivered_at<=%(asof)s) AS historically_delivered,
          count(*) FILTER(WHERE p.delivered_at >= %(from)s
                 AND p.delivered_at < %(until)s
                 AND p.delivered_at<=%(asof)s) AS period_delivered,
          count(*) FILTER(WHERE """ + PAUSED_CODE_SQL + """) AS paused,
          count(*) FILTER(WHERE p.bound_at >= %(from)s AND p.bound_at < %(until)s AND p.bound_at<=%(asof)s) AS period_bound,
          count(*) FILTER(WHERE """ + sellable_code_sql(snapshot=True) + """) AS available,
          count(*) FILTER(WHERE p.status='DISABLED') AS disabled
       FROM promo_codes p LEFT JOIN distributors d ON d.id=p.distributor_id
       WHERE p.created_at<=%(asof)s AND """+vendor_filter,p).fetchone()
    return {**scans,**codes,"conversion_rate": round(scans["converted_visits"]/scans["visits"],4)
            if scans["visits"] else None}


def _csv_value(v):
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.astimezone(BJ_TZ).isoformat()
    if isinstance(v,str) and (v.startswith(("\t","\r","\n")) or v.lstrip().startswith(("=","+","-","@"))):
        return "'" + v
    return v


SNAPSHOT_TTL = timedelta(minutes=3)
SNAPSHOT_MAX_BYTES = 1_900_000


def _principal(user, actor):
    if user:
        return f"vendor:{user['uid']}"
    return "admin:"+str((actor or {}).get("cookie_digest",(actor or {}).get("sub","admin")))


def _snapshot_reply(c, q, view, user, actor, token, blob, offset, export, now):
    rows, fields = blob["items"], blob["fields"]
    if not export:
        if offset >= len(rows) and offset != 0:
            raise HTTPException(422,"游标无效")
        end_i = offset+PAGE_SIZE
        next_cursor = f"{token}:{end_i}" if len(rows)>end_i else None
        # Snapshots created before the aggregate moved can briefly remain in
        # storage. Do not expose their order-day usage beside cumulative totals.
        reply = {k:v for k,v in blob.items() if k not in ("fields", "items")}
        if "usage" in reply["summary"]:
            reply["summary"] = {k:v for k,v in reply["summary"].items() if k!="usage"}
        return {**reply, "snapshot":str(token), "items":rows[offset:end_i], "next_cursor":next_cursor}

    c.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,metadata_json,created_at)
        VALUES (%s,%s,'REPORT_EXPORTED','REPORT',%s,%s::jsonb,%s)""",
        ("VENDOR" if user else "ADMIN",str(user["uid"] if user else (actor or {}).get("sub","admin")),view,
         json.dumps({"snapshot":str(token),"from":blob["from"],"to":blob["to"],"rows":len(rows)},ensure_ascii=False),now))
    io_buf=io.StringIO(newline="")
    w=csv.writer(io_buf)
    def when(ts):
        return _csv_value(datetime.fromisoformat(ts)) if ts else ""
    if q.simple and not user and view == "orders":
        states={"PAID":"已支付","UNPAID":"待支付","CLOSED":"已关闭","REFUNDED":"已退款","ANOMALY_REVIEW":"付款待核",
                "SETTLED":"已到账","PROCESSING":"处理中","NONE":"不计佣","VERIFY":"待核实","CANCELLED":"已取消"}
        def yuan(fen):
            return f"{fen/100:.2f}" if fen is not None else "待核实"
        w.writerow(["统计截至（北京时间）","开始日","结束日（含）","摊位筛选","状态筛选","导出行数"])
        first=blob["from"] and datetime.fromisoformat(blob["from"]).astimezone(BJ_TZ).date()
        last=blob["to"] and datetime.fromisoformat(blob["to"]).astimezone(BJ_TZ).date()-timedelta(days=1)
        w.writerow([when(blob["as_of"]),first or "全部日期",last or "",_csv_value(q.code or q.stall or ""),
                    states.get(q.payment,"全部"),len(rows)])
        w.writerow(["原单号","付款时间（北京时间）","摊位编号","摊位备注","摊主编号","订单状态",
                    "订单金额（元）","顾客实付（元）","成功退款（元）","退款中（元）","应分佣金（元）","分账状态","预计结余（元）"])
        for r in rows:
            verified=r["paid_verified"]
            w.writerow([_csv_value(r["order_no"]),when(r["paid_at"]),_csv_value(r["stall_label"] or ""),
                        _csv_value(r["stall_name"]),r["vendor_id"] or "",states.get(r["payment"],"待核实"),
                        yuan(r["amount_fen"]),yuan(r["customer_fen"]) if verified else "未确认",yuan(r["refund_fen"]),
                        yuan(r["pending_fen"]),yuan(r["expected_fen"]) if verified else "未计入",states.get(r["payout"],"待核实"),
                        yuan(r["amount_fen"]-r["refund_fen"]-r["expected_fen"]) if verified else "未计入"])
        return Response(io_buf.getvalue().encode("utf-8-sig"),media_type="text/csv; charset=utf-8",
                        headers={**NO_STORE,"Content-Disposition":'attachment; filename="hope_orders.csv"'})
    w.writerow(["统计截至(北京时间)", "生效开始（含，北京时间）", "生效结束（不含，北京时间）", "生效范围", "原筛选条件", "导出行数"])
    scope = "该订单全周期（含跨日）" if blob.get("range_mode")=="ORDER_LIFETIME" else "所选时段"
    if q.all_dates:
        scope="全部日期"
    undated = view=="funds" and q.undated
    w.writerow([when(blob["as_of"]),"" if undated else when(blob["from"]),"" if undated else when(blob["to"]),
                "待核日期（不按日期筛选）" if undated else scope,_csv_value(q.model_dump_json()),len(rows)])
    w.writerow(["事件或归集时间(北京时间)",*(f+"(分)" if f.endswith("_fen") else f for f in fields)])
    time_fields={"paid_at","bound_at","delivered_at","split_at"}
    for row in rows:
        w.writerow([when(row["moment"]),*(when(row[f]) if f in time_fields else _csv_value(row[f]) for f in fields)])
    return Response(io_buf.getvalue(),media_type="text/csv; charset=utf-8",
                    headers={**NO_STORE,"Content-Disposition":f'attachment; filename="hope_{view}.csv"'})


def project_usage_for_connection(c, asof) -> dict[str, Any] | None:
    """Use one disclosure policy for all views of cumulative project usage."""
    row = c.execute(f"""
      WITH cohort AS (
        SELECT x.id, x.buyer_user_id, x.write_deadline_at, x.unlock_date, o.product_version
        FROM experiences x JOIN orders o ON o.id=x.order_id
        WHERE o.product_version=2 AND o.created_at<=%(asof)s AND o.paid_at<=%(asof)s
          AND o.first_confirmed_at<=%(asof)s AND {ORDER_FULFILLMENT_VERIFIED}
      ), eligible AS (
        SELECT count(DISTINCT buyer_user_id)>=10 AS release FROM cohort
      ), letters AS (
        SELECT n.experience_id,n.recipient_user_id,bool_or(n.first_read_at<=%(asof)s) AS opened
        FROM sealed_notes n JOIN cohort e ON e.id=n.experience_id
        WHERE e.product_version=2 AND n.status='BOUND' AND n.updated_at<=%(asof)s
        GROUP BY n.experience_id,n.recipient_user_id
      ), facts AS (
        SELECT s.experience_id,s.holder_user_id,s.role,s.mode,s.status,e.product_version,w.id IS NOT NULL AS sealed,
            COALESCE(s.write_deadline_at,e.write_deadline_at)<=%(asof)s AS expired,
            i.id IS NOT NULL AS invited,i.claimed_at<=%(asof)s AS claimed,
            (e.product_version=2 AND i.claimed_at<=%(asof)s
               AND EXISTS(SELECT 1 FROM sealed_notes n WHERE n.experience_id=e.id
                    AND n.attached_invite_id=i.id AND n.status='BOUND'
                    AND n.sender_user_id=e.buyer_user_id AND n.recipient_user_id=s.holder_user_id
                    AND n.updated_at<=%(asof)s)
               AND EXISTS(SELECT 1 FROM sealed_notes n WHERE n.experience_id=e.id
                    AND n.attached_invite_id=i.id AND n.status='BOUND'
                    AND n.sender_user_id=s.holder_user_id AND n.recipient_user_id=e.buyer_user_id
                    AND n.updated_at<=%(asof)s)) AS paired,
            e.unlock_date<=(%(asof)s AT TIME ZONE 'Asia/Shanghai')::date
              AND ((w.id IS NOT NULL AND NOT w.deleted_by_owner) OR l.recipient_user_id IS NOT NULL) AS due,
            wo.opened_at<=%(asof)s OR l.opened AS opened
        FROM cohort e JOIN seats s ON s.experience_id=e.id
        LEFT JOIN sealed_wishes w ON w.seat_id=s.id AND w.sealed_at<=%(asof)s
        LEFT JOIN wish_openings wo ON wo.sealed_wish_id=w.id
        LEFT JOIN letters l ON l.experience_id=e.id AND l.recipient_user_id=s.holder_user_id
        LEFT JOIN LATERAL (
          SELECT id,claimed_at FROM seat_invites WHERE seat_id=s.id AND created_at<=%(asof)s
            AND (revoked_at IS NULL OR revoked_at>%(asof)s) ORDER BY seat_version DESC LIMIT 1
        ) i ON e.product_version=2
      )
      SELECT count(*) FILTER(WHERE role='BUYER') AS buyer_total,
         count(*) FILTER(WHERE role='COMPANION') AS companion_total,
         (SELECT count(*) FROM orders o WHERE {ORDER_CONFIRMED_CASH} AND o.paid_at<=%(asof)s AND coalesce(o.first_confirmed_at,o.paid_at)<=%(asof)s) AS paid_total,
         count(*) FILTER(WHERE role='BUYER' AND sealed) AS buyer_sealed,
         count(*) FILTER(WHERE role='COMPANION' AND sealed) AS invited_sealed,
         count(DISTINCT (experience_id,holder_user_id)) FILTER(WHERE due AND holder_user_id IS NOT NULL) AS due,
         count(DISTINCT (experience_id,holder_user_id)) FILTER(WHERE due AND opened AND holder_user_id IS NOT NULL) AS opened,
         count(*) FILTER(WHERE role='COMPANION' AND mode='UNASSIGNED' AND status IN ('AVAILABLE','EXPIRED')) AS empty_companion,
         count(*) FILTER(WHERE expired AND NOT sealed AND (mode='SELF_WRITE' OR status='INVITED')) AS expired_incomplete,
         count(*) FILTER(WHERE product_version=2 AND role='BUYER' AND expired AND NOT sealed) AS buyer_expired,
         count(*) FILTER(WHERE product_version=2 AND role='COMPANION' AND NOT invited AND NOT expired) AS available,
         count(*) FILTER(WHERE invited AND claimed IS NOT TRUE AND NOT expired) AS pending_claim,
         count(*) FILTER(WHERE claimed) AS claimed,
         count(*) FILTER(WHERE product_version=2 AND role='COMPANION' AND NOT invited AND expired) AS expired_unused,
         count(*) FILTER(WHERE invited AND claimed IS NOT TRUE AND expired) AS expired_unclaimed,
         count(*) FILTER(WHERE claimed AND NOT sealed AND NOT expired) AS claimed_editing,
         count(*) FILTER(WHERE claimed AND NOT sealed AND expired) AS claimed_expired,
         count(*) FILTER(WHERE claimed AND sealed) AS claimed_sealed,
         count(*) FILTER(WHERE role='COMPANION' AND claimed AND sealed AND paired) AS active_pairs
      FROM facts
      WHERE (SELECT release FROM eligible)
      HAVING (SELECT release FROM eligible)
    """, {"asof": asof}).fetchone()
    return _disclose_usage_counts(row) if row is not None else None


def _disclose_usage_counts(row: dict[str, int]) -> dict[str, Any]:
    internal=("buyer_total","companion_total","paid_total","claimed_sealed")
    usage={key:(value if value>=10 else None) for key,value in row.items() if key not in internal}

    def small(count):
        return 0<=count<10

    def visible(key):
        return usage[key] is not None

    all_pairs=row["claimed_sealed"]==row["active_pairs"]
    if any(row[k]<10 for k in ("claimed_editing","claimed_expired","claimed_sealed")):
        usage["claimed"]=None
    if min(row["available"],row["expired_unused"])<10:
        usage["empty_companion"]=None
    if min(row["buyer_expired"],row["expired_unclaimed"],row["claimed_expired"])<10:
        usage["expired_incomplete"]=None
    # Both full denominators are observable in financial reporting. A
    # non-structural remainder of zero is still a data-dependent small cohort.
    for total in (row["paid_total"],row["buyer_total"]):
        for key in ("buyer_sealed","buyer_expired"):
            if abs(total-row[key])<10:
                usage[key]=None
        if visible("buyer_sealed") and visible("buyer_expired") and small(total-row["buyer_sealed"]-row["buyer_expired"]):
            usage["buyer_expired"]=None

    unpaired=row["invited_sealed"]-row["active_pairs"]
    if small(unpaired) and not (all_pairs and unpaired==0):
        usage["invited_sealed"]=None
    # These are alternative descriptions of the SAME non-overlapping
    # companion-seat partitions. Test the financial complement using each
    # description, so hiding one alias cannot leave another derivation.
    empty_parts=(("available","expired_unused"),("empty_companion",))
    claimed_parts=(("claimed",),
                   ("claimed_editing","claimed_expired","active_pairs"),
                   ("claimed_editing","claimed_expired","invited_sealed"))
    priority=("claimed","invited_sealed","empty_companion","active_pairs",
              "expired_unused","expired_unclaimed","claimed_expired","claimed_editing","pending_claim","available")
    while True:
        before=usage.copy()
        for empty in empty_parts:
            for claimed in claimed_parts:
                requested=empty+("pending_claim","expired_unclaimed")+claimed
                shown=tuple(k for k in requested if visible(k))
                if not shown:
                    continue
                remainder=row["companion_total"]-sum(row[k] for k in shown)
                # A complete visible partition summing to the
                # known total has no hidden group; this zero is structural.
                structural=all_pairs and len(shown)==len(requested) and remainder==0
                if small(remainder) and not structural:
                    usage[next(k for k in priority if k in shown)]=None
        # Aggregates must not let an intentionally hidden constituent
        # be recovered by subtracting the other visible constituents.
        if not all(visible(k) for k in ("available","expired_unused")):
            usage["empty_companion"]=None
        if not all(visible(k) for k in ("claimed_editing","claimed_expired","active_pairs")):
            usage["claimed"]=None
        if not visible("active_pairs") and unpaired==0:
            usage["invited_sealed"]=None
        if usage==before:
            break
    expired_parts=("buyer_expired","expired_unclaimed","claimed_expired")
    if not all(visible(k) for k in expired_parts):
        usage["expired_incomplete"]=None
    if any(abs(row["due"]-row[k])<10 for k in ("buyer_sealed","invited_sealed") if row[k]>=10) or (
        row["buyer_sealed"]>=10 and row["active_pairs"]>=10 and
        abs(row["due"]-row["buyer_sealed"]-row["active_pairs"])<10):
        usage["due"]=None
    unopened=row["due"]-row["opened"]
    if visible("due") and visible("opened") and unopened<10:
        usage["opened"]=None
    if visible("due") and min(row["due"],row["opened"],unopened)>=10:
        usage["open_rate"]=round(row["opened"]/row["due"],2)
    return usage


def read_project_usage(pg: PgDatabase, clock: Clock) -> dict[str, Any]:
    """One unsegmented cumulative view; do not derive this from a payment-day report."""
    asof = clock.now_utc()
    with pg.transaction("api") as c:
        usage = project_usage_for_connection(c, asof)
    return {"as_of": asof, "timezone": "Asia/Shanghai", "usage": usage}


def read_report(pg, clock, q, view, user=None, cursor=None, export=False, actor=None, snapshot=None):
    if (q.simple or q.all_dates or q.stall) and (user is not None or view != "orders"):
        raise HTTPException(422, "仅运营订单支持按摊位或全部日期查单")
    if q.all_dates and any((q.start, q.end, q.from_time, q.to_time)):
        raise HTTPException(422, "全部日期不需要起止时间")
    p = _bound(q,clock)
    filter_key=json.dumps([q.model_dump(mode="json"),view],sort_keys=True)
    principal=_principal(user,actor)
    offset=0
    if cursor:
        try:
            raw_token, raw_offset = cursor.split(":",1)
            if snapshot and snapshot != raw_token:
                raise ValueError()
            snapshot=raw_token
            offset=int(raw_offset)
            if offset<1 or offset>=MAX_EXPORT or export:
                raise ValueError()
        except (ValueError,TypeError):
            raise HTTPException(422,"游标无效") from None
    try:
        token=UUID(snapshot) if snapshot else None
    except (TypeError,ValueError,AttributeError):
        raise HTTPException(422,"快照编号无效") from None
    start,end=p["from"],p["until"]
    with pg.transaction("api") as c:
        if token is None:
            c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        filt=_scope(q,p,c,user)
        if view == "funds" and user is not None:
            # Seller money events are limited to their fulfilled sale cohort.
            # The organization still sees and reconciles quarantined cash.
            filt += " AND b.vendor_attributable AND b.paid_verified"
        if token is not None:
            existing=c.execute("""SELECT filters,payload FROM operational_report_snapshots
                WHERE token=%s AND requester=%s AND expires_at>%s""",
                (token,principal,p["asof"])).fetchone()
            if existing is None:
                raise HTTPException(404,"快照已到期或不可见，请重新查询")
            if existing["filters"]!=filter_key:
                raise HTTPException(422,"快照与筛选条件不匹配")
            return _snapshot_reply(c,q,view,user,actor,token,existing["payload"],offset,export,p["asof"])
        order_base = ORDER_VENDOR_BASE if user is not None else ORDER_BASE
        if view=="orders" and user is None and (q.simple or q.all_dates):
            order_base=DESK_ORDER_BASE
            p.update(mch=pg.settings.wxpay_mchid,app=pg.settings.wx_appid)
        base="WITH b AS ("+order_base+"), scoped AS (SELECT * FROM b WHERE "+filt+")"
        if view=="orders":
            identifier="case_ref" if user else "order_no"
            source=f"""SELECT 'O:'||{identifier} AS row_id,scope.*,CASE WHEN paid_verified THEN paid_at ELSE created_at END AS moment
                      FROM scoped scope"""
            fields=("order_no","case_ref","channel","batch","batch_id","vendor_id","code","source","seats","payment","payout","paid_at","amount_fen",
                "customer_fen","refund_fen","expected_fen","split_at","transaction_id","split_no","receiver_detail_no","anomaly_reason")
            summary="""count(*) FILTER(WHERE paid_verified) AS paid_count, count(*) FILTER(WHERE payment='ANOMALY_REVIEW') AS anomaly_count,
                count(*) FILTER(WHERE paid_verified AND source<>'DIRECT_SCAN') AS non_promo_count,
                COALESCE(sum(amount_fen) FILTER(WHERE paid_verified),0) AS gross_fen,
                COALESCE(sum(customer_fen) FILTER(WHERE paid_verified),0) AS known_customer_fen,
                count(*) FILTER(WHERE paid_verified AND customer_fen IS NULL) AS unknown_customer_count,
                COALESCE(sum(refund_fen) FILTER(WHERE paid_verified),0) AS refund_fen,
                COALESCE(sum(expected_fen) FILTER(WHERE paid_verified),0) AS expected_fen,
                COALESCE(sum(expected_fen) FILTER(WHERE paid_verified AND payout='SETTLED'),0) AS settled_fen,
                COALESCE(sum(expected_fen) FILTER(WHERE paid_verified AND payout='PROCESSING'),0) AS processing_fen,
                COALESCE(sum(expected_fen) FILTER(WHERE paid_verified AND payout='VERIFY'),0) AS verify_fen,
                COALESCE(sum(absorbed_fen) FILTER(WHERE paid_verified),0) AS absorbed_fen"""
            window="moment >= %(from)s AND moment < %(until)s AND (NOT paid_verified OR first_confirmed_at<=%(asof)s)"
            if q.all_dates:
                window="TRUE"  # Keep undated rows visible. Recognition is independent of filtering.
            if user is None:
                source = """SELECT s.*, COALESCE(reserved.amount,0) AS pending_fen, pc.label AS stall_label,
                       coalesce(nullif(pc.delivery_note,''),nullif(d.display_name,''),'') AS stall_name
                  FROM (""" + source + """) s
                  LEFT JOIN promo_codes pc ON pc.code=s.code
                  LEFT JOIN distributors d ON d.id=s.vendor_id
                  LEFT JOIN LATERAL (SELECT sum(r.requested_fen) AS amount FROM refunds r
                     WHERE r.order_id=s.id AND (r.status IN ('PENDING','PROCESSING','UNKNOWN_PENDING_QUERY')
                     OR (r.status='ABNORMAL' AND r.external_dispatched))) reserved ON TRUE"""
                summary += ", COALESCE(sum(pending_fen),0) AS pending_fen, " + REVIEW_AMOUNT_SQL
        elif view=="codes":
            source=CODES_ROWS + _code_predicate(p)
            fields=("code","label","batch","batch_id","vendor_id","code_status","delivered_at","bound_at","vendor_name",
                    "visits","visitors","converted_visits","paid_count","gross_fen","expected_fen","settled_fen","processing_fen","verify_fen")
            summary="count(*) FILTER(WHERE code_status='BOUND') AS bound_codes"
            window="TRUE"
        elif view=="vendors":
            if user is not None:
                raise HTTPException(403,"仅项目方可查看摊位排行")
            code_source=CODES_ROWS+_code_predicate(p)
            # An operator may see historical performance for each original vendor;
            # deduplicate people across that vendor's rotated codes.
            source=f"""WITH c AS ({code_source}), grouped AS (
              SELECT vendor_id,vendor_name,array_agg(code ORDER BY moment DESC) AS codes,max(moment) AS moment,
                ARRAY_AGG(DISTINCT batch) FILTER(WHERE batch<>'') AS batches,
                ARRAY_AGG(DISTINCT store_location) FILTER(WHERE store_location<>'') AS locations,
                sum(visits) AS visits,sum(converted_visits) AS converted_visits,
                sum(paid_count) AS paid_count,sum(gross_fen) AS gross_fen,sum(expected_fen) AS expected_fen,
                sum(settled_fen) AS settled_fen,sum(processing_fen) AS processing_fen,sum(verify_fen) AS verify_fen
              FROM c WHERE vendor_id IS NOT NULL GROUP BY vendor_id,vendor_name
            ) SELECT 'V:'||g.vendor_id AS row_id,g.*,v.visitors,
                CASE WHEN g.visits>0 THEN round(g.converted_visits/g.visits,4) END AS conversion_rate
              FROM grouped g CROSS JOIN LATERAL (
                SELECT count(DISTINCT e.buyer_user_id) AS visitors FROM promo_entitlements e
                WHERE e.promo_code=ANY(g.codes) AND e.buyer_openid<>e.distributor_openid
                  AND e.created_at >= %(from)s AND e.created_at < %(until)s AND e.created_at<=%(asof)s
              ) v"""
            fields=("vendor_id","vendor_name","visits","visitors","converted_visits","conversion_rate","paid_count",
                    "gross_fen","expected_fen","settled_fen","processing_fen","verify_fen","batches","locations")
            summary="COALESCE(sum(gross_fen),0) AS gross_fen,COALESCE(sum(verify_fen),0) AS verify_fen"
            window="TRUE"
        else:
            source=("SELECT event_type,vendor_row_id AS row_id,case_ref,order_no,source,batch,code,vendor_id,"
                    "moment,external_no,amount_fen,customer_fen FROM ("+FUNDS_ROWS+") e") if user else FUNDS_ROWS
            fields=("event_type","row_id","order_no","source","batch","code","external_no","amount_fen","customer_fen")
            summary=", ".join(f"COALESCE(sum(amount_fen) FILTER(WHERE event_type='{v}'),0) AS {v.lower()}_fen"
                              for v in ("PAYMENT","SPLIT","REFUND"))
            window="moment IS NULL" if q.undated else "moment >= %(from)s AND moment < %(until)s AND moment <= %(asof)s"
            if q.crossday:
                if user is not None or not q.search or q.undated:
                    raise HTTPException(422,"跨日流水须由运营输入准确的原单或查询编号")
                window="moment IS NOT NULL AND moment <= %(asof)s"
            if q.event:
                p["event"]=q.event
                window+=" AND event_type=%(event)s"
        base+=", src AS ("+source+"), filtered AS (SELECT * FROM src WHERE "+window+") "
        agg=dict(c.execute(base+"SELECT count(*) AS rows, "+summary+" FROM filtered",p).fetchone())
        if not q.simple and view in ("orders","codes"):
            agg["promotion"]=_promotion_totals(c,p,q) if q.source in (None,"DIRECT_SCAN") else None
        if user and view=="orders":
            agg.pop("absorbed_fen",None)
            fields=tuple(f for f in fields if f not in ("order_no","customer_fen","transaction_id","receiver_detail_no","anomaly_reason","vendor_id"))
        elif view=="orders":
            agg["reference_balance_fen"]=agg["gross_fen"]-agg["refund_fen"]-agg["expected_fen"]
        if user and view=="funds":
            fields=("case_ref",)+tuple(f for f in fields if f not in ("order_no","customer_fen","external_no"))
        if user:
            fields=tuple(f for f in fields if f not in ("transaction_id","split_no","vendor_id"))
            agg.pop("known_customer_fen",None)
            agg.pop("unknown_customer_count",None)
        if agg["rows"]>MAX_EXPORT:
            raise HTTPException(422,"匹配超过 20000 行，请缩小日期或筛选后生成快照；不会截断")
        sort = ({"paid_count":"paid_count DESC,","gross":"gross_fen DESC,","verify":"verify_fen DESC,"}.get(q.sort,"")
                if view in ("codes","vendors") else "")
        # Only expose the confirmation boolean on the seller's own row; do not
        # add channel identifiers/evidence or change CSV/commission accounting.
        presentation = (("paid_verified","quoted_commission_fen") if user else ("channel_payment_verified", "paid_verified","quoted_commission_fen","absorbed_fen")) if view=="orders" else ()
        if view=="orders" and user is None:
            presentation += ("pending_fen","stall_name","stall_label")
        rows=c.execute(base+"SELECT moment,"+",".join(dict.fromkeys(("row_id",*fields,*presentation)))+
            " FROM filtered ORDER BY "+sort+" moment DESC NULLS LAST,row_id DESC LIMIT "+str(MAX_EXPORT),p).fetchall()
        lifetime = view=="funds" and q.crossday
        undated = view=="funds" and q.undated
        basis = "该订单全周期（含跨日）；原日期仅作记录" if lifetime else "北京时间；同一快照中的汇总、分页与导出一致"
        if q.all_dates:
            start=end=None
            basis="全部日期，按原单统计"
        blob=jsonable_encoder({"basis":"待核日期；原日期不参与筛选" if undated else basis,
            "range_mode":"UNDATED" if undated else "ORDER_LIFETIME" if lifetime else "PERIOD",
            "as_of":p["asof"],"from":None if lifetime or undated else start,"to":None if lifetime or undated else end,
            "timezone":"Asia/Shanghai","filters":q.model_dump(mode="json"),
            "summary":agg,"items":rows,"fields":fields,"expires_at":p["asof"]+SNAPSHOT_TTL})
        if len(json.dumps(blob,ensure_ascii=False,separators=(",",":")).encode("utf-8"))>SNAPSHOT_MAX_BYTES:
            raise HTTPException(422,"报表内容过大，请缩小日期或筛选")
        token=uuid4()
        # A standalone CSV is read from this stable transaction, but returns
        # no reusable token. Do not consume or evict a pagination snapshot.
        if export:
            return _snapshot_reply(c,q,view,user,actor,token,blob,0,True,p["asof"])
    with pg.transaction("api") as c:
        # The immutable read snapshot was completed above. Lifecycle writes use
        # their own short transaction and serialize only within their slot pool.
        c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                  ("hope:snapshot:vendor" if user else "hope:snapshot:project",))
        # The two DB constraints bound both pool and individual occupancy,
        # including concurrent writers on different API replicas.
        first, last, per_principal = (33, 96, 4) if user else (1, 32, 16)
        try:
            c.execute("""DELETE FROM operational_report_snapshots
                WHERE expires_at<=%s AND slot BETWEEN %s AND %s""", (p["asof"], first, last))
            c.execute("""DELETE FROM operational_report_snapshots
                WHERE slot=(SELECT slot FROM operational_report_snapshots
                    WHERE requester=%s ORDER BY created_at, slot LIMIT 1)
                   AND requester=%s AND %s <= (SELECT count(*) FROM operational_report_snapshots
                                                WHERE requester=%s)""",
                (principal, principal, per_principal, principal))
            row=c.execute("""INSERT INTO operational_report_snapshots
                (slot,token,requester,principal_slot,filters,created_at,expires_at,payload)
                SELECT n,%s,%s,k,%s,%s,%s,%s
                FROM generate_series(%s::integer,%s::integer) n CROSS JOIN generate_series(1,%s::integer) k
                WHERE NOT EXISTS(SELECT 1 FROM operational_report_snapshots s WHERE s.slot=n)
                  AND NOT EXISTS(SELECT 1 FROM operational_report_snapshots s
                                 WHERE s.requester=%s AND s.principal_slot=k)
                ORDER BY n,k LIMIT 1 ON CONFLICT DO NOTHING RETURNING slot""",
                (token,principal,filter_key,p["asof"],p["asof"]+SNAPSHOT_TTL,Jsonb(blob),
                 first,last,per_principal,principal)).fetchone()
        except DatabaseError as exc:
            if exc.sqlstate != "40001":
                raise
            raise HTTPException(503,"报表正在生成，请稍后重试") from None
        if row is None:
            raise HTTPException(503,"临时报表快照已满，请稍后重试")
        return _snapshot_reply(c,q,view,user,actor,token,blob,0,export,p["asof"])


def install_reports(app, pg: PgDatabase, clock: Clock, require_admin, current_user):
    @app.get("/api/hope/admin/reports/usage")
    def get_usage(request: Request, _admin=Depends(require_admin)):
        if request.query_params:
            return JSONResponse({"detail": "项目累计使用情况不支持筛选"}, status_code=422, headers=NO_STORE)
        return JSONResponse(jsonable_encoder(read_project_usage(pg, clock)), headers=NO_STORE)

    def register(prefix, dependency, vendor: bool):
        @app.get(prefix+"/{view}")
        def get_report(view: VIEWS, q: ReportQuery = Depends(), cursor: str | None = Query(None,max_length=80), snapshot: str | None = Query(None,max_length=36),
                       identity=Depends(dependency)):
            data=read_report(pg,clock,q,view,user=identity if vendor else None,cursor=cursor,snapshot=snapshot,actor=identity)
            # Explicit no-store for permitted commercial information, including errors from dependencies.
            return JSONResponse(jsonable_encoder(data), headers=NO_STORE)

        @app.get(prefix+"/{view}/export")
        def export_report(view: VIEWS, q: ReportQuery = Depends(), snapshot: str | None = Query(None,max_length=36),
                          identity=Depends(dependency)):
            return read_report(pg,clock,q,view,user=identity if vendor else None,export=True,actor=identity,snapshot=snapshot)
    register("/api/hope/admin/reports",require_admin,False)
    register("/api/hope/vendor/reports",current_user,True)
