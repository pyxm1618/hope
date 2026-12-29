from __future__ import annotations

import secrets
from datetime import date, datetime, time, timedelta
from typing import Any

from fastapi import HTTPException

from ..qr_gen import build_qr_zip
from .clock import BJ_TZ, Clock
from .code_inventory_facts import sellable_code_sql
from .config import HopeSettings
from .pg import PgDatabase

UNAMBIGUOUS_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"


def _gen_unguessable_suffix(length: int = 10) -> str:
    return "".join(secrets.choice(UNAMBIGUOUS_ALPHABET) for _ in range(length))


def create_promo_batch(
    pg: PgDatabase,
    cfg: HopeSettings,
    clock: Clock,
    *,
    batch_name: str,
    prefix: str,
    count: int,
    expires_in_days: int | None = None,
    operator_id: str = "admin",
) -> list[dict[str, Any]]:
    """Create unguessable promo codes with SEPARATE private activation_tokens."""
    if count < 1 or count > 100:
        raise HTTPException(400, "单次生成数量须在 1-100 之间")
    prefix = prefix.strip().upper()[:8] or "HP"
    now = clock.now_utc()
    expires_at = (now + timedelta(days=expires_in_days)) if expires_in_days else None

    created: list[dict[str, Any]] = []
    with pg.transaction("api") as conn:
        base_seq = int(conn.execute("SELECT COUNT(*) AS c FROM promo_codes").fetchone()["c"])
        for i in range(1, count + 1):
            label = f"{prefix}{base_seq + i:04d}"
            code = f"{label}_{_gen_unguessable_suffix(10)}"
            act_token = "vact_" + secrets.token_urlsafe(24)
            row = conn.execute(
                """
                INSERT INTO promo_codes (
                    code, label, batch_name, activation_token, status, expires_at, created_at, updated_at
                )
                VALUES (%s, %s, %s, %s, 'UNBOUND', %s, %s, %s)
                RETURNING id, code, label, activation_token
                """,
                (code, label, batch_name.strip()[:60] or "DEFAULT", act_token, expires_at, now, now),
            ).fetchone()
            assert row is not None
            created.append(
                {
                    "id": int(row["id"]),
                    "code": row["code"],
                    "label": row["label"],
                    "public_qr_url": f"{cfg.public_base_url.rstrip('/')}/q/{row['code']}",
                    "private_activation_url": f"{cfg.public_base_url.rstrip('/')}/h5/vendor/activate/{row['activation_token']}",
                    "activation_token": row["activation_token"],
                }
            )
        conn.execute(
            """
            INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, metadata_json, created_at)
            VALUES ('ADMIN', %s, 'PROMO_BATCH_CREATED', 'PROMO_BATCH', %s, %s::jsonb, %s)
            """,
            (operator_id, batch_name[:60], f'{{"count":{count}}}', now),
        )
    return created


def export_promo_batch_zip(pg: PgDatabase, cfg: HopeSettings, *, batch_name: str) -> bytes:
    with pg.transaction("api") as conn:
        rows = conn.execute(
            "SELECT label, code FROM promo_codes WHERE batch_name = %s ORDER BY id ASC",
            (batch_name,),
        ).fetchall()
    if not rows:
        raise HTTPException(404, "批次不存在")
    items = [(r["label"], r["code"], f"{cfg.public_base_url.rstrip('/')}/q/{r['code']}") for r in rows]
    return build_qr_zip(items)


def disable_promo_code(pg: PgDatabase, clock: Clock, *, code: str, reason: str, operator_id: str) -> dict[str, Any]:
    """Disable promo code (never reassigns past orders!)."""
    now = clock.now_utc()
    with pg.transaction("api") as conn:
        current=conn.execute("SELECT id FROM promo_codes WHERE code=%s FOR UPDATE",(code.strip().upper(),)).fetchone()
        if current and conn.execute("""SELECT 1 FROM code_activation_invites i JOIN code_activation_applications a
                     ON a.invite_id=i.id WHERE i.code_id=%s AND i.retired_at IS NULL
                     AND a.state IN ('REGISTERING','UNKNOWN')""",(current["id"],)).fetchone():
            raise HTTPException(409,"原收款登记仍在核对，请先核清原登记再作废")
        cur = conn.execute(
            """
            UPDATE promo_codes
            SET status = 'DISABLED', disabled_reason = %s, updated_at = %s
            WHERE code = %s AND status <> 'DISABLED'
            """,
            (reason.strip()[:300], now, code.strip().upper()),
        )
        if cur.rowcount == 0:
            raise HTTPException(404, "推广码不存在或已停用")
        conn.execute(
            """
            UPDATE promo_entitlements
            SET status = 'REVOKED', updated_at = %s
            WHERE promo_code = %s AND status = 'ACTIVE'
            """,
            (now, code.strip().upper()),
        )
        conn.execute(
            """
            INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
            VALUES ('ADMIN', %s, 'PROMO_DISABLED', 'PROMO_CODE', %s, %s, %s)
            """,
            (operator_id, code.strip().upper(), reason.strip()[:300], now),
        )
    return {"code": code.strip().upper(), "status": "DISABLED"}


def get_vendor_dashboard(pg: PgDatabase, *, vendor_openid: str, offset: int = 0, limit: int = 50,
                         clock: Clock | None = None, period: str = "today",start_on:date|None=None,end_on:date|None=None,payout:str|None=None) -> dict[str, Any]:
    # Shared order projection: dashboard and detailed reports use exactly the
    # same independently evidenced commission, refund and payout definitions.
    from .reporting import ORDER_BASE

    now = (clock or Clock()).now_utc()
    today = now.astimezone(BJ_TZ).date()
    last = today - timedelta(days=1 if period == "yesterday" else 0)
    first = date.min if period == "all" else last - timedelta(days=6 if period == "week" else 0)
    if period=="custom":
        if not start_on or not end_on or start_on>end_on or end_on>today or (end_on-start_on).days>365:
            raise HTTPException(422,"请选择有效的开始、结束日（最长366天，不晚于今天）")
        first,last=start_on,end_on
    start = datetime.combine(first, time.min, tzinfo=BJ_TZ) if period != "all" else datetime(1970,1,1,tzinfo=BJ_TZ)
    end = datetime.combine(last+timedelta(days=1), time.min, tzinfo=BJ_TZ)
    with pg.transaction("api") as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        dist = conn.execute("SELECT * FROM distributors WHERE openid=%s", (vendor_openid,)).fetchone()
        if not dist or not dist["identity_verified"]:
            raise HTTPException(404, "当前微信尚未绑定摊主身份")
        codes = conn.execute("""SELECT p.code,p.label,p.status,p.paused_at,
            """ + sellable_code_sql() + """ AS enabled FROM promo_codes p
            JOIN distributors d ON d.id=p.distributor_id
            WHERE p.distributor_id=%(vendor)s ORDER BY p.id DESC""",
            {"now": now, "vendor": dist["id"]}).fetchall()
        p = {"asof":now,"vendor":dist["id"],"from":start,"to":end,"limit":limit,"offset":offset,"payout":payout}
        cte = "WITH b AS ("+ORDER_BASE+"), v AS (SELECT * FROM b WHERE vendor_id=%(vendor)s AND paid_verified AND vendor_attributable AND first_confirmed_at<=%(asof)s), period AS (SELECT * FROM v WHERE paid_at >= %(from)s AND paid_at < %(to)s)"
        stats = conn.execute(cte+""" SELECT count(*) AS eligible_orders,
            count(*) FILTER (WHERE %(payout)s::text IS NULL OR payout=%(payout)s) AS filtered_orders,
            COALESCE(sum(expected_fen),0) AS expected_fen,
            COALESCE(sum(amount_fen),0) AS order_total_fen,
            COALESCE(sum(expected_fen) FILTER (WHERE payout='SETTLED'),0) AS settled_commission_fen,
            COALESCE(sum(expected_fen) FILTER (WHERE payout='PROCESSING'),0) AS processing_commission_fen,
            COALESCE(sum(expected_fen) FILTER (WHERE payout='VERIFY'),0) AS pending_verify_fen,
            count(*) FILTER (WHERE payout='VERIFY') AS pending_verify_count,
            (SELECT COALESCE(sum(expected_fen),0) FROM v WHERE payout='SETTLED'
               AND split_at >= %(from)s AND split_at < %(to)s AND split_at<=%(asof)s) AS arrived_in_period_fen
            FROM period""", p).fetchone()
        valid_scans=conn.execute("""SELECT count(*) AS n FROM promo_entitlements e
            JOIN promo_codes p ON p.id=e.promo_code_id
            WHERE p.distributor_id=%s AND e.buyer_openid<>e.distributor_openid AND e.created_at>=%s AND e.created_at<%s""",(dist["id"],start,end)).fetchone()["n"]
        total_sales=conn.execute(cte+""" SELECT EXISTS (SELECT 1 FROM v) AS any_sale""",p).fetchone()["any_sale"]
        rows = conn.execute(cte+""" SELECT order_no,case_ref,seats,amount_fen,expected_fen,paid_at,payout,split_at,refund_fen
                FROM period WHERE (%(payout)s::text IS NULL OR payout=%(payout)s)
                 ORDER BY paid_at DESC,id DESC LIMIT %(limit)s OFFSET %(offset)s""", p).fetchall()
        labels={"SETTLED":"已到账","PROCESSING":"处理中","VERIFY":"待核实","CANCELLED":"佣金已取消","NONE":"不计佣"}
        return {"vendor_id":int(dist["id"]),"vendor_name":dist["display_name"],"commission_rule":"每笔合资格直接新购固定佣金 ¥3.00",
                "receiver_added":bool(dist["receiver_added"]),"period":period,"payout":payout,"has_sales":total_sales,
                "valid_scans":int(valid_scans),
                "period_start":first.isoformat() if period!="all" else None,"period_end":last.isoformat(),
                "promo_codes":[{"code":r["code"] if r["enabled"] else None,
                   "label":r["label"],"status":"PAUSED" if r["paused_at"] and r["status"]=="BOUND" else r["status"]} for r in codes],
                "summary":{k:int(v) for k,v in stats.items()},
                "next_offset":offset+limit if offset+limit<stats["filtered_orders"] else None,
                "orders":[{"order_ref":r["case_ref"],"case_ref":r["case_ref"],"seat_count":r["seats"],
                    "order_amount_fen":r["amount_fen"],"commission_fen":r["expected_fen"],"refund_fen":r["refund_fen"],
                    "payout_status":labels[r["payout"]],"payout":r["payout"],"paid_at":r["paid_at"].isoformat(),
                    "receiver_success_at":r["split_at"].isoformat() if r["split_at"] else None} for r in rows]}

def get_daily_reconciliation(pg: PgDatabase, *, operator_id: str, clock: Clock, day: date | None = None, offset: int = 0) -> dict[str, Any]:
    """Daily reconciliation ledger: orders, entitlements, expected/actual splits, unfreezes, refunds, absorbed costs."""
    now = clock.now_utc()
    day = day or now.astimezone(BJ_TZ).date()
    start = datetime.combine(day, time.min, tzinfo=BJ_TZ)
    from .reporting import ORDER_BASE
    args = {"asof":now,"from":start,"until":start+timedelta(days=1),"offset":offset}
    # Same owned, independently verified payment cohort as the operational report.
    cohort = """WITH facts AS ("""+ORDER_BASE+"""), day_orders AS (
        SELECT * FROM facts WHERE CASE WHEN paid_verified THEN paid_at ELSE created_at END >= %(from)s
          AND CASE WHEN paid_verified THEN paid_at ELSE created_at END < %(until)s
          AND (NOT paid_verified OR first_confirmed_at<=%(asof)s)
    ) """
    with pg.transaction("api") as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        order_stats = conn.execute(cohort+"""
            SELECT count(*) AS total_orders,
                count(*) FILTER (WHERE paid_verified) AS paid_orders,
                count(*) FILTER (WHERE paid_verified AND payment='REFUNDED') AS refunded_orders,
                count(*) FILTER (WHERE payment='ANOMALY_REVIEW') AS anomaly_orders,
                COALESCE(sum(amount_fen) FILTER (WHERE paid_verified),0) AS gross_paid_fen,
                COALESCE(sum(customer_fen) FILTER (WHERE paid_verified),0) AS payer_total_fen,
                count(*) FILTER (WHERE paid_verified AND customer_fen IS NULL) AS unknown_customer_count,
                COALESCE(sum(expected_fen) FILTER (WHERE paid_verified),0) AS expected_split_fen
            FROM day_orders""",args).fetchone()
        split_stats = conn.execute(cohort+"""
            SELECT count(*) FILTER (WHERE payout='SETTLED') AS split_success_count,
                COALESCE(sum(expected_fen) FILTER (WHERE payout='SETTLED'),0) AS actual_split_fen,
                count(*) FILTER (WHERE payout='PROCESSING') AS split_backlog_count,
                count(*) FILTER (WHERE payout='VERIFY') AS split_alert_count,
                count(*) FILTER (WHERE unfreeze_executed) AS unfrozen_count
            FROM day_orders WHERE paid_verified""", args).fetchone()
        refund_stats = conn.execute(cohort+"""
            SELECT (SELECT count(*) FROM refunds r JOIN day_orders d ON d.id=r.order_id
                    WHERE d.paid_verified AND ((r.status='SUCCESS' AND r.attribution_verified_at<=%(asof)s)
                       OR (r.status='MANUAL_COMPLETED' AND r.succeeded_at<=%(asof)s))) AS completed_refunds,
                COALESCE(sum(refund_fen),0) AS total_refunded_fen,
                COALESCE(sum(absorbed_fen),0) AS absorbed_commission_fen
            FROM day_orders WHERE paid_verified""",args).fetchone()
        exceptions = conn.execute(cohort + """
            , order_reconciliation AS (
                SELECT o.id,o.order_no AS out_trade_no,o.payment AS pay_status,
                    COALESCE(o.raw_split_status,'NONE') AS split_status,
                    CASE WHEN o.paid_verified THEN o.expected_fen ELSE 0 END AS expected_split_fen,
                    CASE WHEN o.paid_verified AND o.payout='SETTLED' THEN o.expected_fen ELSE 0 END AS actual_split_fen,
                    COALESCE(o.unfreeze_executed,FALSE) AS unfreeze_executed,
                    EXISTS(SELECT 1 FROM experiences e WHERE e.order_id=o.id) AS has_experience,
                    r.refund_requests,r.refund_requested_fen,o.refund_fen AS refund_settled_fen,
                    r.refund_needs_review,r.refund_in_progress,
                    EXISTS(SELECT 1 FROM after_sales_appeals a WHERE a.order_id=o.id AND
                           a.status IN ('SUBMITTED','UNDER_REVIEW')) AS appeal_needs_review
                FROM day_orders o
                CROSS JOIN LATERAL (
                    SELECT count(*) AS refund_requests,COALESCE(sum(requested_fen),0) AS refund_requested_fen,
                        COALESCE(bool_or(status IN ('CLOSED','ABNORMAL','SHORT_REFUND_REVIEW')),FALSE) AS refund_needs_review,
                        COALESCE(bool_or(status NOT IN ('SUCCESS','MANUAL_COMPLETED','CLOSED','ABNORMAL','SHORT_REFUND_REVIEW')),FALSE)
                            AS refund_in_progress
                    FROM refunds WHERE order_id=o.id
                ) r
            )
            SELECT *, expected_split_fen-actual_split_fen AS split_difference_fen,
                CASE
                    WHEN pay_status='ANOMALY_REVIEW' THEN 'PAYMENT_REVIEW'
                    WHEN pay_status='PAID' AND NOT has_experience THEN 'MISSING_ENTITLEMENT'
                    WHEN refund_needs_review OR appeal_needs_review THEN 'REFUND_REVIEW'
                    WHEN refund_in_progress THEN 'REFUND_IN_PROGRESS'
                    WHEN split_status IN ('FAILED','MANUAL_REVIEW','UNFROZEN','NONE') THEN 'SPLIT_REVIEW'
                    ELSE 'SPLIT_IN_PROGRESS'
                END AS review_status
            FROM order_reconciliation
            WHERE pay_status='ANOMALY_REVIEW' OR (pay_status='PAID' AND NOT has_experience)
                OR (expected_split_fen<>actual_split_fen AND NOT
                      (pay_status='REFUNDED' AND split_status='UNFROZEN' AND unfreeze_executed
                       AND actual_split_fen=0 AND refund_settled_fen>0))
                OR split_status IN ('FAILED','MANUAL_REVIEW')
                OR refund_needs_review OR refund_in_progress OR appeal_needs_review
            ORDER BY id LIMIT 51 OFFSET %(offset)s""", args).fetchall()
        conn.execute(
            """
            INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, created_at)
            VALUES ('ADMIN', %s, 'RECONCILIATION_VIEWED', 'LEDGER', 'DAILY', %s)
            """,
            (operator_id, now),
        )

        assert order_stats and split_stats and refund_stats
        return {
            "generated_at": now.isoformat(), "day": day.isoformat(),
            "basis": "北京时间付款日（未付款按创建日），按该批订单的最新状态对账；非当日现金流",
            "exceptions": [{k: v for k, v in dict(row, responsible_role="财务运营（非指派人）").items() if k != "id"}
                           for row in exceptions[:50]],
            "next_offset": offset+50 if len(exceptions)>50 else None,
            "orders": {k: int(v) for k, v in dict(order_stats).items()},
            "splits": {k: int(v) for k, v in dict(split_stats).items()},
            "refunds": {k: int(v) for k, v in dict(refund_stats).items()},
            "diff_expected_minus_actual_split_fen": int(order_stats["expected_split_fen"]) - int(split_stats["actual_split_fen"]),
        }


def get_financial_review_queue(pg: PgDatabase, cfg: HopeSettings, *, start: date | None = None,
                               end: date | None = None, vendor_id: int | None = None,
                               reason: str | None = None, desk: bool = False, order_no: str | None = None) -> dict[str, Any]:
    """Actionable reconciliation inbox; no OpenID, phone or wish content is returned."""
    if (start and end and start>end) or end==date.max:
        raise HTTPException(422,"待处理日期区间无效")
    p={"mch":cfg.wxpay_mchid,"app":cfg.wx_appid,"vendor":vendor_id,"reason":reason,
       "order_no": order_no, "ceiling": None if desk else 101,
       "start":datetime.combine(start,time.min,tzinfo=BJ_TZ) if start else None,
       "end":datetime.combine(end+timedelta(days=1),time.min,tzinfo=BJ_TZ) if end else None}
    shared = """ AND (%(order_no)s::text IS NULL OR o.out_trade_no=%(order_no)s) AND o.payment_mchid=%(mch)s AND o.payment_appid=%(app)s
                 AND (%(vendor)s::bigint IS NULL OR o.distributor_id=%(vendor)s) """
    with pg.transaction("api") as conn:
        overview = [] if order_no else conn.execute("""WITH order_scope AS (
            SELECT id,out_trade_no,distributor_id FROM orders WHERE payment_mchid=%(mch)s AND payment_appid=%(app)s
        ), tasks AS (
            SELECT 'CASE:'||c.case_no AS key,CASE WHEN c.author_role='VENDOR' THEN 'VENDOR_CASE' ELSE 'BUYER_CASE' END AS reason,
                o.out_trade_no,o.distributor_id,c.created_at AS seen,c.status,'/h5/cases?role=admin' AS target
            FROM support_cases c JOIN order_scope o ON o.id=c.order_id WHERE c.status<>'CLOSED'
            UNION ALL
            SELECT 'APPEAL:'||a.appeal_no,'APPEAL',o.out_trade_no,o.distributor_id,a.created_at,a.status,'#admin-appeals'
            FROM after_sales_appeals a JOIN order_scope o ON o.id=a.order_id
            WHERE a.status IN ('SUBMITTED','UNDER_REVIEW') AND NOT EXISTS (
              SELECT 1 FROM support_cases c WHERE c.appeal_no=a.appeal_no AND c.status<>'CLOSED')
            UNION ALL
            SELECT 'CLOSE:'||o.out_trade_no,'ORDER_CLOSE_REVIEW',o.out_trade_no,o.distributor_id,j.updated_at,j.status,'#admin-close-review'
            FROM order_scope o JOIN orders live ON live.id=o.id JOIN background_jobs j
              ON j.dedupe_key='order_expire:'||o.out_trade_no AND j.job_type='ORDER_EXPIRE_SYNC'
            WHERE j.status='FAILED' AND live.pay_status='UNPAID'
            UNION ALL
            SELECT 'UNFREEZE:'||o.out_trade_no,'REFUND',o.out_trade_no,o.distributor_id,j.updated_at,
                   CASE WHEN p.unfreeze_channel_closed_at IS NULL THEN 'UNFREEZE_QUERY_ONLY' ELSE 'UNFREEZE_CLOSED_NEEDS_REVIEW' END,'#admin-work-items'
            FROM profit_sharing_intents p JOIN order_scope o ON o.id=p.order_id
            JOIN background_jobs j ON j.dedupe_key='split_unfreeze:'||o.out_trade_no
            WHERE p.unfreeze_out_order_no IS NOT NULL AND NOT p.unfreeze_executed
            AND j.job_type='PROFIT_SHARE_UNFREEZE' AND (p.unfreeze_channel_closed_at IS NOT NULL OR j.status='FAILED')
            UNION ALL
            SELECT 'REFUND:'||r.out_refund_no,'REFUND',o.out_trade_no,o.distributor_id,r.created_at,
                CASE WHEN r.channel='MANUAL_OFFLINE' THEN 'MANUAL_CHANNEL_REQUIRED'
                     WHEN r.rejected_request IS NOT NULL AND NOT r.rejection_recovery_authorized THEN 'CHANNEL_REJECTED'
                     WHEN EXISTS(SELECT 1 FROM background_jobs j WHERE j.dedupe_key='refund:'||r.out_refund_no
                       AND j.job_type='REFUND_EXECUTE' AND j.status='FAILED') THEN 'NEEDS_REVIEW'
                     ELSE r.status END,'#admin-refunds'
            FROM refunds r JOIN order_scope o ON o.id=r.order_id WHERE r.status NOT IN ('SUCCESS','MANUAL_COMPLETED')
            UNION ALL
            SELECT 'CLOCK:'||o.out_trade_no,'PAYMENT_REVIEW',o.out_trade_no,o.distributor_id,live.first_confirmed_at,
                   'PAYMENT_DATE_UNVERIFIED','#admin-work-items' FROM order_scope o JOIN orders live ON live.id=o.id
            WHERE (live.pay_status='ANOMALY_REVIEW' AND live.channel_payment_verified AND live.paid_at IS NULL) OR live.historical_payment_clock_review
            UNION ALL
            SELECT 'SPLITID:'||a.id,'SPLIT_REVIEW',o.out_trade_no,o.distributor_id,a.created_at,
                   'CHANNEL_SPLIT_ID_MISMATCH','#admin-work-items'
            FROM audit_events a JOIN order_scope o ON o.out_trade_no=a.resource_id
            WHERE a.event_type='SPLIT_TERMINAL_ID_CONFLICT' AND a.resource_type='ORDER'
            UNION ALL
            SELECT 'OVERLAP:'||a.id,'REFUND',o.out_trade_no,o.distributor_id,a.created_at,'MANUAL_AND_WX_REFUND','#admin-refunds' FROM audit_events a JOIN order_scope o ON o.out_trade_no=a.resource_id WHERE a.event_type='OVERLAPPING_CHANNEL_REFUND' AND a.resource_type='ORDER'
            UNION ALL
            SELECT 'WATCH:'||f.id,f.signal,o.out_trade_no,o.distributor_id,f.first_seen_at,f.local_state,'/h5/admin/bills'
            FROM hope_financial_watch f LEFT JOIN order_scope o ON o.out_trade_no=f.order_ref
            WHERE f.present AND f.mchid=%(mch)s AND f.appid=%(app)s
            UNION ALL
            SELECT 'BILL:'||d.id,'BILL_DIFFERENCE',o.out_trade_no,o.distributor_id,d.first_seen_at,d.reason,'/h5/admin/bills'
            FROM hope_bill_differences d JOIN hope_bill_imports b ON b.id=d.bill_id
            LEFT JOIN order_scope o ON o.out_trade_no=d.evidence->>'order_ref'
            WHERE b.mchid=%(mch)s AND d.present AND d.status<>'RESOLVED'
        ) SELECT key,reason,out_trade_no,distributor_id,seen,status,target,
             (SELECT x.amount_fen FROM orders x WHERE x.out_trade_no=tasks.out_trade_no) AS order_fen,
             (SELECT x.commission_fen FROM orders x WHERE x.out_trade_no=tasks.out_trade_no) AS commission_fen
             FROM tasks WHERE
              (%(start)s::timestamptz IS NULL OR seen >= %(start)s)
          AND (%(end)s::timestamptz IS NULL OR seen < %(end)s)
          AND (%(vendor)s::bigint IS NULL OR distributor_id = %(vendor)s)
          AND (%(reason)s::text IS NULL OR reason = %(reason)s)
        ORDER BY seen DESC,key DESC LIMIT %(ceiling)s""",p).fetchall()
        if desk and not order_no:
            return {"items":[dict(row,seen=row["seen"].isoformat() if row["seen"] else None) for row in overview]}
        refunds = conn.execute(
            """
            SELECT r.out_refund_no,r.closed_manual_authorized_at, r.channel, r.requested_fen, r.actual_refund_fen,
                   r.status, r.last_error, r.updated_at, o.out_trade_no, o.channel_payment_verified,
                   r.external_dispatched AS can_query_original, r.short_refund_diff_fen,
                   (r.external_dispatched AND r.rejected_request IS NOT NULL AND r.wx_refund_id='' AND r.attribution_verified_at IS NULL
                    AND r.status IN ('PROCESSING','UNKNOWN_PENDING_QUERY')) AS rejected_recovery_available,
                   (r.channel='WECHAT_API' AND r.status='PENDING' AND NOT r.external_dispatched
                    AND r.wx_refund_id='' AND r.attribution_verified_at IS NULL AND initial.status='FAILED'
                    AND initial.last_error=r.last_error
                    AND r.last_error IN ('REFUND_WAITING_FOR_UNFREEZE','REFUND_ORIGINAL_UNVERIFIED')) IS TRUE AS needs_original_resume,
                   ap.appeal_no, ap.status AS appeal_status, slow.status AS slow_job_status, slow.run_after AS next_query_at,
                   slow.attempts AS query_attempts, slow.max_attempts AS max_query_attempts
            FROM refunds r JOIN orders o ON o.id = r.order_id
            LEFT JOIN after_sales_appeals ap ON ap.id = r.appeal_id
            LEFT JOIN background_jobs initial ON initial.dedupe_key='refund:' || r.out_refund_no
                 AND initial.job_type='REFUND_EXECUTE'
            LEFT JOIN background_jobs slow ON slow.dedupe_key = 'refund_slow:' || r.out_refund_no
            WHERE r.status NOT IN ('SUCCESS', 'MANUAL_COMPLETED')
            """+shared+"""
              AND (%(start)s::timestamptz IS NULL OR r.created_at>=%(start)s)
              AND (%(end)s::timestamptz IS NULL OR r.created_at<%(end)s)
              AND (%(reason)s::text IS NULL OR %(reason)s='REFUND')
            ORDER BY r.created_at ASC, r.id ASC LIMIT (%(ceiling)s-1)
            """,p
        ).fetchall()
        appeals = conn.execute(
            """
            SELECT ap.appeal_no, ap.status, ap.reason_code, ap.reason_detail, ap.created_at,
                   ap.exceeds_365_days, o.out_trade_no, o.amount_fen
            FROM after_sales_appeals ap JOIN orders o ON o.id = ap.order_id
            WHERE ap.status IN ('SUBMITTED', 'UNDER_REVIEW')
            """+shared+"""
              AND (%(start)s::timestamptz IS NULL OR ap.created_at>=%(start)s)
              AND (%(end)s::timestamptz IS NULL OR ap.created_at<%(end)s)
              AND (%(reason)s::text IS NULL OR %(reason)s IN ('APPEAL','BUYER_CASE'))
            ORDER BY ap.created_at ASC, ap.id ASC LIMIT (%(ceiling)s-1)
            """,p
        ).fetchall()
        return {
            "items":[dict(row,seen=row["seen"].isoformat()) for row in overview[:100]],
            "truncated":len(overview)>100,
            "refunds": [
                {
                    **dict(row),
                    "updated_at": row["updated_at"].isoformat(),
                    "closed_manual_authorized_at": row["closed_manual_authorized_at"].isoformat() if row["closed_manual_authorized_at"] else None,
                    "next_query_at": row["next_query_at"].isoformat() if row["next_query_at"] else None,
                    "manual_check_required": row["status"] in ('ABNORMAL', 'SHORT_REFUND_REVIEW', 'CLOSED')
                    or row["slow_job_status"] == 'FAILED'
                    or row["last_error"] in ('REFUND_WAITING_FOR_UNFREEZE','REFUND_ORIGINAL_UNVERIFIED','HISTORICAL_REFUND_RESUME_REVIEW'),
                }
                for row in refunds
            ],
            "appeals": [dict(row,created_at=row["created_at"].isoformat()) for row in appeals],
        }


def get_funnel_metrics(pg: PgDatabase, clock: Clock | None = None, *, inventory_filters=None) -> dict[str, Any]:
    """Privacy-preserving operational metrics (Docs/README.md §4): ZERO wish body text!"""
    from .code_inventory_facts import inventory_totals
    from .reporting import ORDER_CONFIRMED_CASH, ORDER_VENDOR_ATTRIBUTABLE, project_usage_for_connection

    asof = (clock or Clock()).now_utc()
    with pg.transaction("api") as conn:
        codes = inventory_totals(conn, asof, **(inventory_filters or {}))
        converted = conn.execute(f"""SELECT count(*) AS n FROM promo_entitlements e
            JOIN orders o ON o.id=e.consumed_order_id
            WHERE {ORDER_VENDOR_ATTRIBUTABLE} AND o.first_confirmed_at<=%s""", (asof,)).fetchone()["n"]
        scans = int(conn.execute("""SELECT COUNT(*) AS c FROM promo_entitlements
            WHERE buyer_openid<>distributor_openid AND created_at<=%s""", (asof,)).fetchone()["c"])
        paid = int(conn.execute(f"""SELECT COUNT(*) AS c FROM orders o
            WHERE {ORDER_CONFIRMED_CASH} AND o.paid_at<=%s
            AND COALESCE(o.first_confirmed_at,o.paid_at)<=%s""", (asof,asof)).fetchone()["c"])
        usage = project_usage_for_connection(conn, asof) or {}
        split_backlog = int(
            conn.execute("SELECT COUNT(*) AS c FROM profit_sharing_intents WHERE status IN ('PENDING', 'PROCESSING')").fetchone()["c"]
        )
        sms_failed = int(
            conn.execute("SELECT COUNT(*) AS c FROM sms_subscriptions WHERE status = 'FAILED_FINAL'").fetchone()["c"]
        )
        ai_cost = conn.execute(
            """
            SELECT COUNT(*) AS calls,
                   COUNT(*) FILTER (WHERE NOT success) AS failed_calls,
                   COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                   COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                   COALESCE(SUM(estimated_cost_micro_yuan), 0) AS total_micro_yuan
            FROM ai_usage_ledger
            """
        ).fetchone()
        assert ai_cost is not None
        return {
            "as_of": asof.isoformat(),
            "funnel": {
                "promo_scans": scans, "qualified_scan_paid_orders": int(converted),
                "qualified_conversion_rate": round(converted / scans, 4) if scans else None,
                "promo_codes": dict(codes),
                "paid_orders": paid,
                "buyer_sealed": usage.get("buyer_sealed"),
                "companion_sealed": usage.get("invited_sealed"),
                "opened_wishes": usage.get("opened"),
            },
            "ops": {
                "split_backlog": split_backlog,
                "sms_failed_final": sms_failed,
                "ai_calls": int(ai_cost["calls"]),
                "ai_failed_calls": int(ai_cost["failed_calls"]),
                "ai_prompt_tokens": int(ai_cost["prompt_tokens"]),
                "ai_completion_tokens": int(ai_cost["completion_tokens"]),
                "ai_estimated_cost_yuan": round(int(ai_cost["total_micro_yuan"]) / 1_000_000, 6),
            },
        }


def get_cash_flow(pg: PgDatabase, *, clock: Clock, day: date | None = None,
                  offset: int = 0, undated: bool = False) -> dict[str, Any]:
    """Confirmed channel events, not the paid-order cohort or the bank balance."""
    day = day or clock.now_utc().astimezone(BJ_TZ).date()
    start = datetime.combine(day, time.min, tzinfo=BJ_TZ)
    event_rows = """
        WITH events AS (
            SELECT 'payment' AS type, 'payment:'||o.out_trade_no AS event_id,
                o.out_trade_no, o.transaction_id AS external_id, CASE WHEN NOT o.historical_payment_clock_review THEN o.paid_at END AS event_at,
                o.amount_fen AS amount_fen, o.payer_total_fen AS customer_amount_fen
            FROM orders o
            WHERE (o.channel_payment_verified OR o.pay_status IN ('PAID','REFUNDED') OR (
                o.pay_status='ANOMALY_REVIEW' AND EXISTS(SELECT 1 FROM experiences e
                WHERE e.order_id=o.id AND e.paid_at=o.paid_at)))
                AND NULLIF(o.transaction_id,'') IS NOT NULL
            UNION ALL
            SELECT 'split', 'split:'||s.out_order_no, s.out_trade_no,
                   NULLIF(s.wx_detail_id,''), s.channel_event_at, s.amount_fen, NULL::integer
            FROM profit_sharing_intents s WHERE s.status='SUCCESS'
            UNION ALL
            SELECT 'refund', 'refund:'||r.out_refund_no, o.out_trade_no,
                   CASE WHEN r.status!='MANUAL_COMPLETED' THEN NULLIF(r.wx_refund_id,'') END, r.channel_event_at, r.actual_refund_fen, r.channel_customer_refund_fen
            FROM refunds r JOIN orders o ON o.id=r.order_id
            WHERE r.actual_refund_fen>0 AND (
                r.status IN ('SUCCESS','MANUAL_COMPLETED') OR (r.status='SHORT_REFUND_REVIEW'
                AND r.attribution_verified_at IS NOT NULL AND r.channel_event_at IS NOT NULL
                AND NULLIF(r.wx_refund_id,'') IS NOT NULL))
            UNION ALL
            SELECT 'refund','refund-wx:'||r.out_refund_no,o.out_trade_no,r.wx_refund_id,
                r.overlapping_wx_event_at,r.overlapping_wx_refund_fen,r.overlapping_wx_customer_fen
            FROM refunds r JOIN orders o ON o.id=r.order_id WHERE r.overlapping_wx_seen_at IS NOT NULL
        )
    """
    where = "event_at IS NULL" if undated else "event_at >= %s AND event_at < %s"
    args = () if undated else (start, start + timedelta(days=1))
    with pg.transaction("api") as conn:
        result = conn.execute(event_rows + """
            SELECT type, count(*) AS count, sum(amount_fen) AS amount_fen
            FROM events WHERE """ + where + " GROUP BY type", args).fetchall()
        rows = conn.execute(event_rows + """SELECT * FROM events WHERE """ + where
                            + " ORDER BY event_at DESC NULLS LAST, event_id LIMIT 51 OFFSET %s",
                            (*args, offset)).fetchall()
    summary = {k: {"count": 0, "amount_fen": 0} for k in ("payment", "split", "refund")}
    for row in result:
        summary[row["type"]] = {"count": int(row["count"]), "amount_fen": int(row["amount_fen"])}
    balance = summary["payment"]["amount_fen"] - summary["split"]["amount_fen"] - summary["refund"]["amount_fen"]
    return {"day": None if undated else day.isoformat(), "undated": undated, "summary": summary,
            "net_amount_fen": None if undated else balance,
            "next_offset": offset+50 if len(rows)>50 else None,
            "events": [dict(r, event_at=r["event_at"].astimezone(BJ_TZ).isoformat() if r["event_at"] else None)
                       for r in rows[:50]]}
