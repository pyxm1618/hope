"""Read-only operational reports; no external accounting calls."""
from __future__ import annotations

import csv
import io
import json
from datetime import date, datetime, time, timedelta
from typing import Any, Literal

from fastapi import Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field

from .clock import BJ_TZ, Clock
from .pg import PgDatabase

NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
VIEWS = Literal["orders", "funds", "codes"]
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
    undated: bool = False


ORDER_BASE = """
    SELECT o.id,o.out_trade_no AS order_no,o.payment_channel AS channel,o.transaction_id,
      o.distributor_id AS vendor_id, COALESCE(p.batch_name,'') AS batch,
      (to_jsonb(p)->>'inventory_batch_id')::bigint AS batch_id, o.promo_code AS code,
      to_jsonb(o)->>'vendor_case_ref' AS case_ref,
      o.entry_source AS source,o.seat_count AS seats,o.pay_status AS payment,o.anomaly_reason,
      o.paid_at,o.created_at, o.first_confirmed_at,
      o.amount_fen,o.payer_total_fen AS customer_fen,s.out_order_no AS split_no,
      s.wx_detail_id AS receiver_detail_no,s.channel_event_at AS split_at,s.receiver_success_at,
      o.absorbed_commission_fen AS absorbed_fen,
      (o.pay_status IN ('PAID','REFUNDED') OR (o.pay_status='ANOMALY_REVIEW' AND EXISTS(
        SELECT 1 FROM experiences e WHERE e.order_id=o.id AND e.paid_at=o.paid_at))) AS paid_verified,
      CASE WHEN o.commission_fen=0 THEN 'NONE'
           WHEN s.status='SUCCESS' THEN 'SETTLED'
           WHEN s.status='CANCELLED' AND s.receiver_success_at IS NULL AND COALESCE(r.settled_full_fen,0)>=o.amount_fen THEN 'CANCELLED'
           WHEN s.status='CANCELLED' THEN 'VERIFY'
           WHEN o.pay_status='ANOMALY_REVIEW' OR s.status IN ('FAILED','MANUAL_REVIEW','PAUSED','UNFROZEN','UNFREEZING') THEN 'VERIFY'
           ELSE 'PROCESSING' END AS payout,
      CASE WHEN s.status='CANCELLED' AND s.receiver_success_at IS NULL AND COALESCE(r.settled_full_fen,0)>=o.amount_fen THEN 0 ELSE o.commission_fen END AS expected_fen,
      COALESCE(r.refund_fen,0) AS refund_fen
    FROM orders o LEFT JOIN promo_codes p ON p.code=o.promo_code
    LEFT JOIN profit_sharing_intents s ON s.order_id=o.id
    LEFT JOIN LATERAL (
      SELECT sum(actual_refund_fen) AS refund_fen,
          sum(actual_refund_fen) FILTER (WHERE status IN ('SUCCESS','MANUAL_COMPLETED')) AS settled_full_fen FROM refunds
      WHERE order_id=o.id AND ((attribution_verified_at <= %(asof)s AND
          (status='SUCCESS' OR (status='SHORT_REFUND_REVIEW' AND channel_event_at IS NOT NULL)))
          OR (status='MANUAL_COMPLETED' AND succeeded_at<=%(asof)s))
    ) r ON TRUE
    WHERE o.created_at <= %(asof)s
"""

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
      r.channel_event_at,NULLIF(r.wx_refund_id,''),r.actual_refund_fen,r.channel_customer_refund_fen
    FROM scoped o JOIN refunds r ON r.order_id=o.id WHERE r.actual_refund_fen>0 AND
    ((r.status IN ('SUCCESS','SHORT_REFUND_REVIEW') AND r.attribution_verified_at<=%(asof)s
      AND (r.status='SUCCESS' OR r.channel_event_at IS NOT NULL))
     OR (r.status='MANUAL_COMPLETED' AND r.succeeded_at<=%(asof)s))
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
        row=conn.execute("SELECT id FROM distributors WHERE openid=%s AND status='ACTIVE' AND identity_verified AND receiver_added",
                         (str(user["openid"]),)).fetchone()
        if not row:
            raise HTTPException(403,"没有已核验的摊主身份")
        if q.vendor_id is not None and q.vendor_id != row["id"]:
            raise HTTPException(403,"只能查询自己的经营数据")
        params["vendor_id"]=row["id"]
    parts = []
    for name in ("batch","batch_id","vendor_id","code","source","seats","payment","payout"):
        value = params.get(name,getattr(q,name))
        if value is not None:
            params[name] = value
            parts.append(f"b.{name} = %({name})s")
    if q.search:
        params["search"]=q.search
        parts.append("b.case_ref=%(search)s" if user is not None else """(b.order_no=%(search)s OR b.transaction_id=%(search)s OR b.split_no=%(search)s
              OR b.receiver_detail_no=%(search)s OR EXISTS(SELECT 1 FROM refunds x
                  WHERE x.order_id=b.id AND %(search)s IN (x.out_refund_no,x.wx_refund_id)))""")
    return " AND ".join(parts) or "TRUE"


CODE_SCOPE = {
    "batch": "p.batch_name", "batch_id": "(to_jsonb(p)->>'inventory_batch_id')::bigint",
    "vendor_id": "p.distributor_id", "code": "p.code",
}


def _code_predicate(p):
    return " AND ".join(f"{col}=%({name})s" for name,col in CODE_SCOPE.items() if name in p) or "TRUE"


CODES_ROWS = """
    SELECT 'C:'||p.code AS row_id,p.code,p.label,p.batch_name AS batch,
      (to_jsonb(p)->>'inventory_batch_id')::bigint AS batch_id,p.distributor_id AS vendor_id,
      (to_jsonb(p)->>'delivered_at')::timestamptz AS delivered_at,p.bound_at,p.created_at AS moment,
      CASE WHEN p.status='DISABLED' THEN 'REVOKED'
           WHEN to_jsonb(p)->>'paused_at' IS NOT NULL THEN 'PAUSED'
           WHEN p.expires_at<=%(asof)s THEN 'EXPIRED'
           ELSE p.status END AS code_status,
      v.visits,v.visitors,v.converted_visits,o.paid_count,o.expected_fen,o.settled_fen,o.processing_fen,o.verify_fen
    FROM promo_codes p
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
       SELECT count(*) AS paid_count,COALESCE(sum(x.expected_fen),0) AS expected_fen,
          COALESCE(sum(x.expected_fen) FILTER(WHERE x.payout='SETTLED'),0) AS settled_fen,
          COALESCE(sum(x.expected_fen) FILTER(WHERE x.payout='PROCESSING'),0) AS processing_fen,
          COALESCE(sum(x.expected_fen) FILTER(WHERE x.payout='VERIFY'),0) AS verify_fen
       FROM scoped x WHERE x.code=p.code AND x.paid_verified AND x.first_confirmed_at<=%(asof)s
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
          count(*) FILTER(WHERE bound_at<=%(asof)s) AS historically_bound,
          count(*) FILTER(WHERE (to_jsonb(p)->>'delivered_at')::timestamptz<=%(asof)s) AS historically_delivered,
          count(*) FILTER(WHERE (to_jsonb(p)->>'delivered_at')::timestamptz >= %(from)s
                 AND (to_jsonb(p)->>'delivered_at')::timestamptz < %(until)s
                 AND (to_jsonb(p)->>'delivered_at')::timestamptz<=%(asof)s) AS period_delivered,
          count(*) FILTER(WHERE to_jsonb(p)->>'paused_at' IS NOT NULL AND status='BOUND') AS paused,
          count(*) FILTER(WHERE bound_at >= %(from)s AND bound_at < %(until)s AND bound_at<=%(asof)s) AS period_bound,
          count(*) FILTER(WHERE status='DISABLED') AS disabled
       FROM promo_codes p WHERE p.created_at<=%(asof)s AND """+vendor_filter,p).fetchone()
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


def read_report(pg, clock, q, view, user=None, cursor=None, export=False, actor=None):
    p = _bound(q,clock)
    filter_key=json.dumps([q.model_dump(mode="json"),p["from"].isoformat(),p["until"].isoformat(),view,str(user["uid"]) if user else None],sort_keys=True)
    if cursor:
        try:
            cur=json.loads(cursor)
            if cur["filters"] != filter_key:
                raise ValueError()
            p["asof"]=datetime.fromisoformat(cur["asof"])
            p["cursor_time"]=datetime.fromisoformat(cur["moment"])
            p["cursor_id"]=str(cur["id"])
            if p["asof"].tzinfo is None or p["asof"]>clock.now_utc() or p["cursor_time"].tzinfo is None:
                raise ValueError()
        except (ValueError,TypeError,KeyError):
            raise HTTPException(422,"游标与筛选条件不匹配") from None
    start,end=p["from"],p["until"]
    with pg.transaction("api") as c:
        c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"+("" if export else ", READ ONLY"))
        filt=_scope(q,p,c,user)
        base="WITH b AS ("+ORDER_BASE+"), scoped AS (SELECT * FROM b WHERE "+filt+")"
        if view=="orders":
            identifier="case_ref" if user else "order_no"
            source=f"""SELECT 'O:'||{identifier} AS row_id,scope.*,CASE WHEN paid_verified THEN paid_at ELSE created_at END AS moment
                      FROM scoped scope"""
            fields=("order_no","channel","batch","batch_id","vendor_id","code","source","seats","payment","payout","paid_at","amount_fen",
                "customer_fen","refund_fen","expected_fen","transaction_id","split_no","receiver_detail_no","anomaly_reason")
            summary="""count(*) FILTER(WHERE paid_verified) AS paid_count, count(*) FILTER(WHERE NOT paid_verified AND payment='ANOMALY_REVIEW') AS anomaly_count,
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
        elif view=="codes":
            source=CODES_ROWS + _code_predicate(p)
            fields=("code","label","batch","batch_id","vendor_id","code_status","delivered_at","bound_at",
                    "visits","visitors","converted_visits","paid_count","expected_fen","settled_fen","processing_fen","verify_fen")
            summary="count(*) FILTER(WHERE code_status='BOUND') AS bound_codes"
            window="TRUE"
        else:
            source=("SELECT event_type,vendor_row_id AS row_id,case_ref,order_no,source,batch,code,vendor_id,"
                    "moment,external_no,amount_fen,customer_fen FROM ("+FUNDS_ROWS+") e") if user else FUNDS_ROWS
            fields=("event_type","row_id","order_no","source","batch","code","external_no","amount_fen","customer_fen")
            summary=", ".join(f"COALESCE(sum(amount_fen) FILTER(WHERE event_type='{v}'),0) AS {v.lower()}_fen"
                              for v in ("PAYMENT","SPLIT","REFUND"))
            window="moment IS NULL" if q.undated else "moment >= %(from)s AND moment < %(until)s AND moment <= %(asof)s"
            if q.event:
                p["event"]=q.event
                window+=" AND event_type=%(event)s"
        base+=", src AS ("+source+"), filtered AS (SELECT * FROM src WHERE "+window+") "
        agg=dict(c.execute(base+"SELECT count(*) AS rows, "+summary+" FROM filtered",p).fetchone())
        if view == "orders":
            usage=c.execute(base+"""
              SELECT count(*) FILTER(WHERE s.role='BUYER' AND w.id IS NOT NULL) AS buyer_sealed,
                 count(*) FILTER(WHERE s.role='COMPANION' AND w.id IS NOT NULL) AS invited_sealed,
                 count(*) FILTER(WHERE s.mode='GIFT_BY_BUYER' AND s.status='GIFT_SEALED') AS gifted_sealed,
                 count(*) FILTER(WHERE w.id IS NOT NULL AND w.unlock_date<=(%(asof)s AT TIME ZONE 'Asia/Shanghai')::date) AS due,
                 count(*) FILTER(WHERE w.id IS NOT NULL AND w.unlock_date<=(%(asof)s AT TIME ZONE 'Asia/Shanghai')::date
                     AND wo.opened_at<=%(asof)s) AS opened,
                 count(*) FILTER(WHERE s.role='COMPANION' AND s.mode='UNASSIGNED' AND s.status IN ('AVAILABLE','EXPIRED')) AS empty_companion,
                 count(*) FILTER(WHERE e.write_deadline_at<=%(asof)s AND w.id IS NULL
                    AND (s.mode='SELF_WRITE' OR s.status='INVITED')) AS expired_incomplete
              FROM filtered f JOIN experiences e ON e.order_id=f.id JOIN seats s ON s.experience_id=e.id
              LEFT JOIN sealed_wishes w ON w.seat_id=s.id AND w.sealed_at<=%(asof)s
              LEFT JOIN wish_openings wo ON wo.sealed_wish_id=w.id
              WHERE f.paid_verified""",p).fetchone()
            agg["usage"]=dict(usage,open_rate=round(usage["opened"]/usage["due"],4) if usage["due"] else None)
        if view in ("orders","codes"):
            agg["promotion"]=_promotion_totals(c,p,q) if q.source in (None,"DIRECT_SCAN") else None
        if user and view=="orders":
            agg.pop("absorbed_fen",None)
            fields=("case_ref",)+fields
            fields=tuple(f for f in fields if f not in ("order_no","customer_fen","transaction_id","receiver_detail_no","anomaly_reason","vendor_id"))
        elif view=="orders":
            agg["reference_balance_fen"]=agg["gross_fen"]-agg["refund_fen"]-agg["expected_fen"]
        if user and view=="funds":
            fields=("case_ref",)+tuple(f for f in fields if f not in ("order_no","customer_fen","external_no"))
        if user:
            fields=tuple(f for f in fields if f not in ("transaction_id","split_no","vendor_id"))
            agg.pop("known_customer_fen",None)
            agg.pop("unknown_customer_count",None)
        if export and agg["rows"]>MAX_EXPORT:
            raise HTTPException(422,"匹配超过 20000 行，请缩小日期或筛选后导出；不会截断")
        pagination=(" WHERE (COALESCE(moment,'0001-01-01T00:00:00+00'),row_id)<(%(cursor_time)s,%(cursor_id)s)"
                    if cursor else "")
        p["limit"]=MAX_EXPORT if export else PAGE_SIZE+1
        rows=c.execute(base+"SELECT moment,"+",".join(dict.fromkeys(("row_id",*fields)))+
            " FROM filtered"+pagination+" ORDER BY moment DESC NULLS LAST,row_id DESC LIMIT %(limit)s",p).fetchall()
        if export:
            c.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,metadata_json,created_at)
                VALUES (%s,%s,'REPORT_EXPORTED','REPORT',%s,%s::jsonb,%s)""",
                ("VENDOR" if user else "ADMIN",str((actor or {}).get("uid",(actor or {}).get("sub","admin"))),
                 view,json.dumps({"start":start.date().isoformat(),"end":(end-timedelta(days=1)).date().isoformat(),
                                  "rows":len(rows)},ensure_ascii=False),p["asof"]))
    if export:
        io_buf=io.StringIO(newline="")
        w=csv.writer(io_buf)
        w.writerow(["统计截至(北京时间)", "开始（含，北京时间）", "结束（不含，北京时间）", "筛选条件", "导出行数"])
        w.writerow([_csv_value(p["asof"]),_csv_value(start),_csv_value(end),_csv_value(q.model_dump_json()),len(rows)])
        w.writerow(["事件或归集时间(北京时间)",*(f+"(分)" if f.endswith("_fen") else f for f in fields)])
        for row in rows:
            w.writerow([_csv_value(row["moment"]),*(_csv_value(row[f]) for f in fields)])
        return Response(io_buf.getvalue(),media_type="text/csv; charset=utf-8",
                        headers={**NO_STORE,"Content-Disposition":f'attachment; filename="hope_{view}.csv"'})
    next_cursor=None
    if len(rows)>PAGE_SIZE:
        last=rows[PAGE_SIZE-1]
        next_cursor=json.dumps({"filters":filter_key,"asof":p["asof"].isoformat(),
                    "moment":(last["moment"] or datetime.fromisoformat("0001-01-01T00:00:00+00:00")).isoformat(),"id":last["row_id"]})
    return {"basis":"北京时间；状态按已有本地凭证，不是历史时点重建","as_of":p["asof"],
            "from":start,"to":end,"timezone":"Asia/Shanghai","filters":q.model_dump(mode="json"),

            "summary":agg,"items":rows[:PAGE_SIZE],"next_cursor":next_cursor}


def install_reports(app, pg: PgDatabase, clock: Clock, require_admin, current_user):
    def register(prefix, dependency, vendor: bool):
        @app.get(prefix+"/{view}")
        def get_report(view: VIEWS, q: ReportQuery = Depends(), cursor: str | None = Query(None,max_length=2048),
                       identity=Depends(dependency)):
            data=read_report(pg,clock,q,view,user=identity if vendor else None,cursor=cursor)
            # Explicit no-store for permitted commercial information, including errors from dependencies.
            from fastapi.encoders import jsonable_encoder
            from fastapi.responses import JSONResponse
            return JSONResponse(jsonable_encoder(data), headers=NO_STORE)

        @app.get(prefix+"/{view}/export")
        def export_report(view: VIEWS, q: ReportQuery = Depends(), identity=Depends(dependency)):
            return read_report(pg,clock,q,view,user=identity if vendor else None,export=True,actor=identity)
    register("/api/hope/admin/reports",require_admin,False)
    register("/api/hope/vendor/reports",current_user,True)
