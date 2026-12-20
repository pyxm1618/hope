from __future__ import annotations

import secrets
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException

from ..qr_gen import build_qr_zip
from .clock import Clock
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
    if count < 1 or count > 200:
        raise HTTPException(400, "单次生成数量须在 1-200 之间")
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


def get_vendor_dashboard(pg: PgDatabase, *, vendor_openid: str) -> dict[str, Any]:
    """
    Vendor sees ONLY own order summary, fixed ¥3 commission, and status (处理中 / 已到账 / 待核实).
    ZERO buyer wish content, ZERO buyer PII!
    """
    with pg.transaction("api") as conn:
        dist = conn.execute("SELECT * FROM distributors WHERE openid = %s", (vendor_openid,)).fetchone()
        if dist is None:
            raise HTTPException(404, "当前微信尚未绑定摊主身份")

        codes = conn.execute(
            "SELECT code, label, status, bound_at FROM promo_codes WHERE distributor_openid = %s ORDER BY id DESC",
            (vendor_openid,),
        ).fetchall()

        rows = conn.execute(
            """
            SELECT o.out_trade_no, o.seat_count, o.amount_fen, o.commission_fen, o.pay_status,
                   o.paid_at, o.first_confirmed_at,
                   psi.status AS split_status, psi.first_requested_at, psi.receiver_success_at,
                   psi.actual_arrival_at, psi.last_error
            FROM orders o
            LEFT JOIN profit_sharing_intents psi ON psi.order_id = o.id
            WHERE o.distributor_openid = %s
              AND o.entry_source = 'DIRECT_SCAN'
              AND o.pay_status IN ('PAID', 'REFUNDED')
              AND o.commission_fen = 300
            ORDER BY o.paid_at DESC NULLS LAST
            LIMIT 200
            """,
            (vendor_openid,),
        ).fetchall()

        def _vendor_status(split_status: str | None) -> str:
            if split_status == "SUCCESS":
                return "已到账"
            if split_status in ("PENDING", "PROCESSING", "PAUSED"):
                return "处理中"
            return "待核实"

        settled_fen = sum(int(r["commission_fen"]) for r in rows if r["split_status"] == "SUCCESS")
        pending_fen = sum(int(r["commission_fen"]) for r in rows if r["split_status"] in ("PENDING", "PROCESSING", "PAUSED"))
        review_count = sum(1 for r in rows if _vendor_status(r["split_status"]) == "待核实")

        items = [
            {
                "order_ref": f"***{r['out_trade_no'][-6:]}",
                "seat_count": int(r["seat_count"]),
                "order_amount_fen": int(r["amount_fen"]),
                "commission_fen": int(r["commission_fen"]),
                "payout_status": _vendor_status(r["split_status"]),
                "paid_at": r["paid_at"].isoformat() if r["paid_at"] else None,
                "receiver_success_at": r["receiver_success_at"].isoformat() if r["receiver_success_at"] else None,
            }
            for r in rows
        ]

        return {
            "vendor_name": dist["display_name"],
            "receiver_added": bool(dist["receiver_added"]),
            "promo_codes": [
                {"code": c["code"], "label": c["label"], "status": c["status"]}
                for c in codes
            ],
            "commission_rule": "每笔合资格直接新购固定佣金 ¥3.00（与套餐人数无关）",
            "summary": {
                "eligible_orders": len(rows),
                "settled_commission_fen": settled_fen,
                "processing_commission_fen": pending_fen,
                "pending_verify_count": review_count,
            },
            "orders": items,
        }


def get_daily_reconciliation(pg: PgDatabase, *, operator_id: str, clock: Clock) -> dict[str, Any]:
    """Daily reconciliation ledger: orders, entitlements, expected/actual splits, unfreezes, refunds, absorbed costs."""
    now = clock.now_utc()
    with pg.transaction("api") as conn:
        order_stats = conn.execute(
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
                      AND COALESCE(psi.status, 'PENDING') <> 'CANCELLED'
                ), 0) AS expected_split_fen
            FROM orders o
            LEFT JOIN profit_sharing_intents psi ON psi.order_id = o.id
            """
        ).fetchone()
        split_stats = conn.execute(
            """
            SELECT
                COUNT(*) FILTER (WHERE status = 'SUCCESS') AS split_success_count,
                COALESCE(SUM(amount_fen) FILTER (WHERE status = 'SUCCESS'), 0) AS actual_split_fen,
                COUNT(*) FILTER (WHERE status IN ('PENDING', 'PROCESSING')) AS split_backlog_count,
                COUNT(*) FILTER (WHERE status IN ('MANUAL_REVIEW', 'FAILED')) AS split_alert_count,
                COUNT(*) FILTER (WHERE unfreeze_executed) AS unfrozen_count
            FROM profit_sharing_intents
            """
        ).fetchone()
        refund_stats = conn.execute(
            """
            SELECT
                COUNT(*) FILTER (WHERE status IN ('SUCCESS', 'MANUAL_COMPLETED')) AS completed_refunds,
                COALESCE(SUM(actual_refund_fen) FILTER (WHERE status IN ('SUCCESS', 'MANUAL_COMPLETED')), 0) AS total_refunded_fen,
                (SELECT COALESCE(SUM(absorbed_commission_fen), 0) FROM orders) AS absorbed_commission_fen
            FROM refunds
            """
        ).fetchone()

        conn.execute(
            """
            INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, created_at)
            VALUES ('ADMIN', %s, 'RECONCILIATION_VIEWED', 'LEDGER', 'DAILY', %s)
            """,
            (operator_id, now),
        )

        assert order_stats and split_stats and refund_stats
        return {
            "generated_at": now.isoformat(),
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
        return {
            "funnel": {
                "promo_scans": scans,
                "paid_orders": paid,
                "buyer_sealed": buyer_sealed,
                "companion_sealed": companion_sealed,
                "opened_wishes": opened,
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
