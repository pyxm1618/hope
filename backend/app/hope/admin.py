from __future__ import annotations

import secrets
from datetime import date, datetime, time, timedelta
from typing import Any

from fastapi import HTTPException

from ..qr_gen import build_qr_zip
from .clock import BJ_TZ, Clock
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
                         clock: Clock | None = None, period: str = "today") -> dict[str, Any]:
    # Shared order projection: dashboard and detailed reports use exactly the
    # same independently evidenced commission, refund and payout definitions.
    from .reporting import ORDER_BASE

    now = (clock or Clock()).now_utc()
    today = now.astimezone(BJ_TZ).date()
    last = today - timedelta(days=1 if period == "yesterday" else 0)
    first = date.min if period == "all" else last - timedelta(days=6 if period == "week" else 0)
    start = datetime.combine(first, time.min, tzinfo=BJ_TZ) if period != "all" else datetime(1970,1,1,tzinfo=BJ_TZ)
    end = datetime.combine(last+timedelta(days=1), time.min, tzinfo=BJ_TZ)
    with pg.transaction("api") as conn:
        dist = conn.execute("SELECT * FROM distributors WHERE openid=%s", (vendor_openid,)).fetchone()
        if not dist or not dist["identity_verified"]:
            raise HTTPException(404, "当前微信尚未绑定摊主身份")
        codes = conn.execute("""SELECT code,label,status,paused_at,
            (status='BOUND' AND paused_at IS NULL AND (expires_at IS NULL OR expires_at>%s)
             AND delivered_at IS NOT NULL) AS enabled FROM promo_codes
             WHERE distributor_id=%s ORDER BY id DESC""", (now,dist["id"])).fetchall()
        p = {"asof":now,"vendor":dist["id"],"from":start,"to":end,"limit":limit,"offset":offset}
        cte = "WITH b AS ("+ORDER_BASE+"), v AS (SELECT * FROM b WHERE vendor_id=%(vendor)s AND source='DIRECT_SCAN' AND paid_verified AND first_confirmed_at<=%(asof)s), period AS (SELECT * FROM v WHERE paid_at >= %(from)s AND paid_at < %(to)s)"
        stats = conn.execute(cte+""" SELECT count(*) AS eligible_orders,
            COALESCE(sum(expected_fen),0) AS expected_fen,
            COALESCE(sum(expected_fen) FILTER (WHERE payout='SETTLED'),0) AS settled_commission_fen,
            COALESCE(sum(expected_fen) FILTER (WHERE payout='PROCESSING'),0) AS processing_commission_fen,
            COALESCE(sum(expected_fen) FILTER (WHERE payout='VERIFY'),0) AS pending_verify_fen,
            count(*) FILTER (WHERE payout='VERIFY') AS pending_verify_count,
            (SELECT COALESCE(sum(expected_fen),0) FROM v WHERE payout='SETTLED'
               AND split_at >= %(from)s AND split_at < %(to)s AND split_at<=%(asof)s) AS arrived_in_period_fen
            FROM period""", p).fetchone()
        rows = conn.execute(cte+""" SELECT order_no,case_ref,seats,amount_fen,expected_fen,paid_at,payout,split_at,refund_fen
                FROM period ORDER BY paid_at DESC,id DESC LIMIT %(limit)s OFFSET %(offset)s""", p).fetchall()
        labels={"SETTLED":"已到账","PROCESSING":"处理中","VERIFY":"待核实","CANCELLED":"佣金已取消","NONE":"不计佣"}
        return {"vendor_name":dist["display_name"],"commission_rule":"每笔合资格直接新购固定佣金 ¥3.00",
                "receiver_added":bool(dist["receiver_added"]),"period":period,
                "promo_codes":[{"code":r["code"] if r["enabled"] and dist["status"]=="ACTIVE" and dist["receiver_added"] else None,
                   "label":r["label"],"status":"PAUSED" if r["paused_at"] and r["status"]=="BOUND" else r["status"]} for r in codes],
                "summary":{k:int(v) for k,v in stats.items()},
                "next_offset":offset+limit if offset+limit<stats["eligible_orders"] else None,
                "orders":[{"order_ref":r["case_ref"],"case_ref":r["case_ref"],"seat_count":r["seats"],
                    "order_amount_fen":r["amount_fen"],"commission_fen":r["expected_fen"],"refund_fen":r["refund_fen"],
                    "payout_status":labels[r["payout"]],"paid_at":r["paid_at"].isoformat(),
                    "receiver_success_at":r["split_at"].isoformat() if r["split_at"] else None} for r in rows]}

def get_daily_reconciliation(pg: PgDatabase, *, operator_id: str, clock: Clock, day: date | None = None, offset: int = 0) -> dict[str, Any]:
    """Daily reconciliation ledger: orders, entitlements, expected/actual splits, unfreezes, refunds, absorbed costs."""
    now = clock.now_utc()
    day = day or now.astimezone(BJ_TZ).date()
    start = datetime.combine(day, time.min, tzinfo=BJ_TZ)
    window = (start, start + timedelta(days=1))
    # Cohort based on confirmed payment date, or creation date for unpaid orders.
    cohort = """WITH day_orders AS (SELECT * FROM orders WHERE
        COALESCE(paid_at,created_at) >= %s AND COALESCE(paid_at,created_at) < %s) """
    with pg.transaction("api") as conn:
        order_stats = conn.execute(cohort +
            """
            SELECT
                COUNT(*) AS total_orders,
                COUNT(*) FILTER (WHERE o.pay_status = 'PAID') AS paid_orders,
                COUNT(*) FILTER (WHERE o.pay_status = 'REFUNDED') AS refunded_orders,
                COUNT(*) FILTER (WHERE o.pay_status = 'ANOMALY_REVIEW') AS anomaly_orders,
                COALESCE(SUM(o.amount_fen) FILTER (WHERE o.pay_status IN ('PAID', 'REFUNDED')), 0) AS gross_paid_fen,
                COALESCE(SUM(o.payer_total_fen) FILTER (WHERE o.pay_status IN ('PAID', 'REFUNDED')), 0) AS payer_total_fen,
                COALESCE(SUM(o.commission_fen) FILTER (
                    WHERE o.pay_status IN ('PAID', 'REFUNDED')
                      AND o.profit_sharing_enabled
                      AND NOT (COALESCE(psi.status,'NONE')='CANCELLED'
                          AND psi.receiver_success_at IS NULL
                          AND (SELECT COALESCE(sum(fr.actual_refund_fen),0) FROM refunds fr
                               WHERE fr.order_id=o.id AND fr.status IN ('SUCCESS','MANUAL_COMPLETED'))>=o.amount_fen)
                ), 0) AS expected_split_fen
            FROM day_orders o
            LEFT JOIN profit_sharing_intents psi ON psi.order_id = o.id
            """, window
        ).fetchone()
        split_stats = conn.execute(cohort +
            """
            SELECT
                COUNT(*) FILTER (WHERE status = 'SUCCESS') AS split_success_count,
                COALESCE(SUM(amount_fen) FILTER (WHERE status = 'SUCCESS'), 0) AS actual_split_fen,
                COUNT(*) FILTER (WHERE status IN ('PENDING', 'PROCESSING')) AS split_backlog_count,
                COUNT(*) FILTER (WHERE status IN ('MANUAL_REVIEW', 'FAILED')) AS split_alert_count,
                COUNT(*) FILTER (WHERE unfreeze_executed) AS unfrozen_count
            FROM profit_sharing_intents WHERE order_id IN (SELECT id FROM day_orders)
            """, window
        ).fetchone()
        refund_stats = conn.execute(cohort +
            """
            SELECT
                COUNT(*) FILTER (WHERE status IN ('SUCCESS', 'MANUAL_COMPLETED')) AS completed_refunds,
                COALESCE(SUM(actual_refund_fen) FILTER (WHERE status IN ('SUCCESS', 'MANUAL_COMPLETED')), 0) AS total_refunded_fen,
                (SELECT COALESCE(SUM(absorbed_commission_fen), 0) FROM day_orders) AS absorbed_commission_fen
            FROM refunds WHERE order_id IN (SELECT id FROM day_orders)
            """, window
        ).fetchone()

        exceptions = conn.execute(cohort + """
            , order_reconciliation AS (
                SELECT o.id, o.out_trade_no, o.pay_status,
                    COALESCE(psi.status,'NONE') AS split_status,
                    CASE WHEN o.pay_status IN ('PAID','REFUNDED') AND o.profit_sharing_enabled
                         AND NOT (COALESCE(psi.status,'NONE')='CANCELLED'
                          AND psi.receiver_success_at IS NULL
                          AND (SELECT COALESCE(sum(fr.actual_refund_fen),0) FROM refunds fr
                               WHERE fr.order_id=o.id AND fr.status IN ('SUCCESS','MANUAL_COMPLETED'))>=o.amount_fen) THEN o.commission_fen ELSE 0 END AS expected_split_fen,
                    CASE WHEN psi.status='SUCCESS' THEN psi.amount_fen ELSE 0 END AS actual_split_fen,
                    COALESCE(psi.unfreeze_executed, FALSE) AS unfreeze_executed,
                    EXISTS(SELECT 1 FROM experiences e WHERE e.order_id=o.id) AS has_experience,
                    r.refund_requests, r.refund_requested_fen, r.refund_settled_fen,
                    r.refund_needs_review, r.refund_in_progress,
                    EXISTS(SELECT 1 FROM after_sales_appeals a WHERE a.order_id=o.id AND
                           a.status IN ('SUBMITTED','UNDER_REVIEW')) AS appeal_needs_review
                FROM day_orders o
                LEFT JOIN profit_sharing_intents psi ON psi.order_id=o.id
                CROSS JOIN LATERAL (
                    SELECT count(*) AS refund_requests,
                        COALESCE(sum(requested_fen),0) AS refund_requested_fen,
                        COALESCE(sum(actual_refund_fen) FILTER (WHERE status IN ('SUCCESS','MANUAL_COMPLETED')),0) AS refund_settled_fen,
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
                OR expected_split_fen<>actual_split_fen OR split_status IN ('FAILED','MANUAL_REVIEW')
                OR refund_needs_review OR refund_in_progress OR appeal_needs_review
            ORDER BY id LIMIT 51 OFFSET %s""", (*window,offset)).fetchall()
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


def get_financial_review_queue(pg: PgDatabase) -> dict[str, Any]:
    """Actionable reconciliation inbox; no OpenID, phone or wish content is returned."""
    with pg.transaction("api") as conn:
        refunds = conn.execute(
            """
            SELECT r.out_refund_no, r.channel, r.requested_fen, r.actual_refund_fen,
                   r.status, r.last_error, r.updated_at, o.out_trade_no,
                   ap.appeal_no, slow.status AS slow_job_status, slow.run_after AS next_query_at,
                   slow.attempts AS query_attempts, slow.max_attempts AS max_query_attempts
            FROM refunds r JOIN orders o ON o.id = r.order_id
            LEFT JOIN after_sales_appeals ap ON ap.id = r.appeal_id
            LEFT JOIN background_jobs slow ON slow.dedupe_key = 'refund_slow:' || r.out_refund_no
            WHERE r.status NOT IN ('SUCCESS', 'MANUAL_COMPLETED')
            ORDER BY r.created_at ASC, r.id ASC LIMIT 100
            """
        ).fetchall()
        appeals = conn.execute(
            """
            SELECT ap.appeal_no, ap.status, ap.reason_code, ap.reason_detail,
                   ap.exceeds_365_days, o.out_trade_no, o.amount_fen
            FROM after_sales_appeals ap JOIN orders o ON o.id = ap.order_id
            WHERE ap.status IN ('SUBMITTED', 'UNDER_REVIEW')
            ORDER BY ap.created_at ASC, ap.id ASC LIMIT 100
            """
        ).fetchall()
        return {
            "refunds": [
                {
                    **dict(row),
                    "updated_at": row["updated_at"].isoformat(),
                    "next_query_at": row["next_query_at"].isoformat() if row["next_query_at"] else None,
                    "manual_check_required": row["status"] in ('ABNORMAL', 'SHORT_REFUND_REVIEW', 'CLOSED')
                    or row["slow_job_status"] == 'FAILED',
                }
                for row in refunds
            ],
            "appeals": [dict(row) for row in appeals],
        }


def get_funnel_metrics(pg: PgDatabase) -> dict[str, Any]:
    """Privacy-preserving operational metrics (Docs/README.md §4): ZERO wish body text!"""
    with pg.transaction("api") as conn:
        codes = conn.execute("""SELECT count(*) AS generated,
            count(*) FILTER (WHERE status='BOUND') AS active_bound,
            count(*) FILTER (WHERE status='UNBOUND') AS unbound,
            count(*) FILTER (WHERE status='DISABLED') AS disabled FROM promo_codes""").fetchone()
        converted = conn.execute("""SELECT count(*) AS n FROM promo_entitlements e
            JOIN orders o ON o.id=e.consumed_order_id WHERE o.pay_status IN ('PAID','REFUNDED')
            AND o.profit_sharing_enabled""").fetchone()["n"]
        scans = int(conn.execute("SELECT COUNT(*) AS c FROM promo_entitlements").fetchone()["c"])
        paid = int(conn.execute("SELECT COUNT(*) AS c FROM orders WHERE pay_status IN ('PAID', 'REFUNDED')").fetchone()["c"])
        buyer_sealed = int(
            conn.execute(
                """
                SELECT COUNT(*) AS c FROM sealed_wishes sw
                JOIN seats s ON s.id = sw.seat_id
                WHERE s.role = 'BUYER'
                """
            ).fetchone()["c"]
        )
        companion_sealed = int(
            conn.execute(
                """
                SELECT COUNT(*) AS c FROM sealed_wishes sw
                JOIN seats s ON s.id = sw.seat_id
                WHERE s.role = 'COMPANION'
                """
            ).fetchone()["c"]
        )
        opened = int(conn.execute("SELECT COUNT(*) AS c FROM wish_openings").fetchone()["c"])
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
        cohort = conn.execute("SELECT count(DISTINCT buyer_user_id) AS n FROM experiences").fetchone()["n"]
        def disclose(n):
            return n if cohort >= 10 and n >= 10 else None
        return {
            "funnel": {
                "promo_scans": scans, "qualified_scan_paid_orders": int(converted),
                "qualified_conversion_rate": round(converted / scans, 4) if scans else None,
                "promo_codes": dict(codes),
                "paid_orders": paid,
                "buyer_sealed": disclose(buyer_sealed),
                "companion_sealed": disclose(companion_sealed),
                "opened_wishes": disclose(opened),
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
                o.out_trade_no, o.transaction_id AS external_id, o.paid_at AS event_at,
                o.amount_fen AS amount_fen, o.payer_total_fen AS customer_amount_fen
            FROM orders o
            WHERE (o.pay_status IN ('PAID','REFUNDED') OR (
                o.pay_status='ANOMALY_REVIEW' AND EXISTS(SELECT 1 FROM experiences e
                WHERE e.order_id=o.id AND e.paid_at=o.paid_at)))
                AND NULLIF(o.transaction_id,'') IS NOT NULL
            UNION ALL
            SELECT 'split', 'split:'||s.out_order_no, s.out_trade_no,
                   NULLIF(s.wx_detail_id,''), s.channel_event_at, s.amount_fen, NULL::integer
            FROM profit_sharing_intents s WHERE s.status='SUCCESS'
            UNION ALL
            SELECT 'refund', 'refund:'||r.out_refund_no, o.out_trade_no,
                   NULLIF(r.wx_refund_id,''), r.channel_event_at, r.actual_refund_fen, r.channel_customer_refund_fen
            FROM refunds r JOIN orders o ON o.id=r.order_id
            WHERE r.actual_refund_fen>0 AND (
                r.status IN ('SUCCESS','MANUAL_COMPLETED') OR (r.status='SHORT_REFUND_REVIEW'
                AND r.attribution_verified_at IS NOT NULL AND r.channel_event_at IS NOT NULL
                AND NULLIF(r.wx_refund_id,'') IS NOT NULL))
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
