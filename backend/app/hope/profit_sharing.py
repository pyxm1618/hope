from __future__ import annotations

from contextlib import nullcontext
import json
import secrets
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException

from ..wechat_pay import PayResult, WeChatPayError, WeChatPayGateway, translate_wx_split_error
from .financial_diagnostics import safe_financial_reason, split_log_json
from .clock import Clock, order_deadline
from .config import COMMISSION_RULE_VERSION, FIXED_COMMISSION_FEN, HopeSettings
from .jobs import (
    ClaimedJob,
    complete_job_in_tx,
    enqueue_job,
    fail_job_in_tx,
    pause_job_by_dedupe_key,
    reschedule_job_in_tx,
)
from . import unfreeze_evidence
from .orders import _fulfill_verified_order, compute_split_cap_check
from .pg import PgDatabase
from .refund_entitlements import finish_full_refund

RETRYABLE_WX_CODES = {"ORDER_NOT_READY", "PROCESSING", "FREQUENCY_LIMITED", "SYSTEM_ERROR", "SYSTEMERROR", "RATELIMIT_EXCEEDED"}
OPEN_APPEAL_STATUSES = ("SUBMITTED", "UNDER_REVIEW", "APPROVED_REFUND", "MANUAL_CHANNEL_REQUIRED")
REFUND_BASES = {
    "PAYMENT_ERROR": "误扣或重复扣款",
    "NON_DELIVERY": "未按约交付",
    "SERVICE_FAILURE": "服务故障",
    "STATUTORY": "依法应退",
    "CONTRACTUAL": "依约应退",
}


def _log_split(
    conn: Any,
    *,
    order_id: int,
    intent_id: int | None,
    out_trade_no: str,
    out_order_no: str,
    action: str,
    http_status: int,
    response_body: str,
    now: datetime,
) -> None:
    conn.execute(
        """
        INSERT INTO profit_sharing_logs (
            order_id, intent_id, out_trade_no, out_order_no,
            action, http_status, response_body, created_at
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (order_id, intent_id, out_trade_no, out_order_no, action, http_status, split_log_json(response_body), now),
    )


def _is_verified_unsplit_amount(res: PayResult, transaction_id: str) -> bool:
    return (
        res.http_status in (200, 201)
        and res.data.get("transaction_id") == transaction_id
        and type(res.data.get("unsplit_amount")) is int
        and res.data["unsplit_amount"] >= 0
    )


def _backoff_seconds(attempts: int) -> int:
    schedule = [10, 20, 45, 90, 180, 300, 600, 1200]
    idx = min(max(0, attempts - 1), len(schedule) - 1)
    return schedule[idx]


def _verify_receiver_success(
    data: dict[str, Any],
    *,
    expected_tx_id: str,
    expected_out_order_no: str,
    expected_openid: str,
    expected_amount: int,
) -> tuple[str, str, str, str]:
    wx_tx = str(data.get("transaction_id") or "").strip()
    wx_out = str(data.get("out_order_no") or "").strip()
    wx_order_id = str(data.get("order_id") or "").strip()
    state = str(data.get("state") or "").upper()

    if not isinstance(data.get("order_id"), str) or not wx_order_id:
        return "MISMATCH", "", "", "MISSING_CHANNEL_SPLIT_ID"
    if not wx_tx or wx_tx != expected_tx_id:
        return "MISMATCH", "", wx_order_id, "TX_MISMATCH"
    if not wx_out or wx_out != expected_out_order_no:
        return "MISMATCH", "", wx_order_id, "OUT_ORDER_NO_MISMATCH"

    receivers = data.get("receivers")
    if not isinstance(receivers, list):
        if state == "PROCESSING":
            return "PROCESSING", "", wx_order_id, "PROCESSING"
        return "MISMATCH", "", wx_order_id, "MISSING_RECEIVERS_ARRAY"

    matched: dict[str, Any] | None = None
    for rec in receivers:
        if not isinstance(rec, dict):
            continue
        if rec.get("type") == "PERSONAL_OPENID" and rec.get("account") == expected_openid:
            matched = rec
            break

    if matched is None:
        if state == "PROCESSING":
            return "PROCESSING", "", wx_order_id, "PROCESSING_NO_DETAIL_YET"
        return "MISMATCH", "", wx_order_id, "RECEIVER_DETAIL_NOT_FOUND_OR_UNFREEZE_ONLY"

    raw_amount = matched.get("amount")
    if not isinstance(raw_amount, int) or isinstance(raw_amount, bool):
        return "MISMATCH", "", wx_order_id, "MISSING_RECEIVER_AMOUNT"
    rec_amount = int(raw_amount)
    rec_result = str(matched.get("result") or "").upper()
    detail_id = str(matched.get("detail_id") or "").strip()

    if rec_amount != expected_amount:
        return "MISMATCH", detail_id, wx_order_id, f"AMOUNT_MISMATCH:{rec_amount}!={expected_amount}"

    if rec_result == "SUCCESS":
        if not detail_id:
            return "MISMATCH", "", wx_order_id, "MISSING_RECEIVER_DETAIL_ID"
        return "SUCCESS", detail_id, wx_order_id, ""
    if rec_result == "PENDING":
        return "PROCESSING", detail_id, wx_order_id, "RECEIVER_PENDING"
    if rec_result == "CLOSED":
        if state == "PROCESSING":
            return "PROCESSING", detail_id, wx_order_id, "RECEIVER_CLOSED_ORDER_PROCESSING"
        if state != "FINISHED":
            return "MISMATCH", detail_id, wx_order_id, "UNKNOWN_ORDER_STATE"
        if not detail_id:
            return "MISMATCH", "", wx_order_id, "MISSING_RECEIVER_DETAIL_ID"
        return "FAILED", detail_id, wx_order_id, "RECEIVER_CLOSED"
    return "MISMATCH", detail_id, wx_order_id, "UNKNOWN_RECEIVER_RESULT"


def _channel_event_time(value: Any) -> datetime | None:
    """Never replace missing evidence with the processing timestamp."""
    if not isinstance(value, str) or "T" not in value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else None


def _receiver_event_time(data: dict[str, Any], detail_id: str, account: str) -> datetime | None:
    return next((_channel_event_time(r.get("finish_time")) for r in data.get("receivers", [])
                 if isinstance(r, dict) and r.get("detail_id") == detail_id
                 and r.get("account") == account and r.get("type") == "PERSONAL_OPENID"
                 and r.get("result") == "SUCCESS"), None)


UNFREEZE_VERIFIED_CLOSED = "UNFREEZE_MERCHANT_RECEIVER_CLOSED"


def _unfreeze_pending(intent: Any) -> bool:
    return bool(
        intent and intent["unfreeze_out_order_no"] and not intent["unfreeze_executed"]
        and intent["unfreeze_channel_closed_at"] is None
    )


def _refund_blocked_by_unfreeze(conn: Any, order_id: int) -> bool:
    # Caller already holds the canonical order row lock used by both workers.
    return _unfreeze_pending(conn.execute(
        "SELECT unfreeze_out_order_no, unfreeze_executed, unfreeze_channel_closed_at "
        "FROM profit_sharing_intents WHERE order_id = %s", (order_id,),
    ).fetchone())


def _has_open_refund(conn: Any, order_id: int, *, exclude_refund_id: int | None = None) -> bool:
    """A reserved refund or a channel result whose money status is unknown."""
    return (
        conn.execute(
            """
            SELECT 1 FROM refunds
            WHERE order_id = %s AND (%s::bigint IS NULL OR id <> %s)
              AND (status IN ('PENDING', 'PROCESSING', 'UNKNOWN_PENDING_QUERY', 'SHORT_REFUND_REVIEW')
                   OR (status = 'ABNORMAL' AND external_dispatched = TRUE))
            LIMIT 1
            """,
            (order_id, exclude_refund_id, exclude_refund_id),
        ).fetchone()
        is not None
    )


def _has_open_financial_holds(conn: Any, order_id: int) -> bool:
    """Initial dispatch requires no refund reservation or open appeal."""
    if conn.execute("SELECT 1 FROM refunds WHERE order_id=%s AND overlapping_wx_seen_at IS NOT NULL LIMIT 1",(order_id,)).fetchone():
        return True
    if _has_open_refund(conn, order_id):
        return True
    return (
        conn.execute(
            "SELECT 1 FROM after_sales_appeals WHERE order_id = %s AND status = ANY(%s) LIMIT 1",
            (order_id, list(OPEN_APPEAL_STATUSES)),
        ).fetchone()
        is not None
    )


def _compute_committed_refund_fen(conn: Any, order_id: int, *, exclude_refund_id: int | None = None) -> int:
    """
    Fix C04: Unknown/in-flight/dispatched-abnormal refunds MUST keep their reservation
    so total committed refunds can NEVER exceed order.amount_fen!
    Only verified CLOSED or never-dispatched ABNORMAL rows release reservation.
    """
    sql = """
        SELECT COALESCE(SUM(
            CASE
                WHEN status IN ('SUCCESS', 'MANUAL_COMPLETED') THEN COALESCE(actual_refund_fen, requested_fen)+COALESCE(overlapping_wx_refund_fen,0)
                WHEN status IN ('PENDING', 'PROCESSING', 'UNKNOWN_PENDING_QUERY', 'SHORT_REFUND_REVIEW') THEN requested_fen
                WHEN status = 'CLOSED' AND EXISTS (SELECT 1 FROM after_sales_appeals a WHERE a.id=refunds.appeal_id AND a.status IN ('APPROVED_REFUND','MANUAL_CHANNEL_REQUIRED')) THEN requested_fen
                WHEN status = 'ABNORMAL' AND external_dispatched = TRUE THEN requested_fen
                ELSE 0
            END
        ), 0) AS s
        FROM refunds
        WHERE order_id = %s
    """
    if exclude_refund_id is not None:
        return int(conn.execute(sql + " AND id <> %s", (order_id, exclude_refund_id)).fetchone()["s"])
    return int(conn.execute(sql, (order_id,)).fetchone()["s"])


def _reconcile_absorbed_commission_if_refund_completed(
    conn: Any,
    order: dict[str, Any],
    now: datetime,
) -> int:
    """
    Fix R02: If a split's verified external SUCCESS arrives AFTER a refund already finalized,
    immediately book the company-absorbed ¥300 commission on the order & finalized refund!
    """
    if int(order.get("absorbed_commission_fen") or 0) > 0:
        return 0
    done_ref = conn.execute(
        """
        SELECT id FROM refunds
        WHERE order_id = %s AND status IN ('SUCCESS', 'MANUAL_COMPLETED')
        ORDER BY id ASC LIMIT 1
        FOR UPDATE
        """,
        (order["id"],),
    ).fetchone()
    if done_ref is None:
        return 0
    conn.execute(
        "UPDATE orders SET absorbed_commission_fen = %s, updated_at = %s WHERE id = %s",
        (FIXED_COMMISSION_FEN, now, order["id"]),
    )
    conn.execute(
        "UPDATE refunds SET split_already_succeeded = TRUE, company_absorbed_commission_fen = %s, updated_at = %s WHERE id = %s",
        (FIXED_COMMISSION_FEN, now, done_ref["id"]),
    )
    return FIXED_COMMISSION_FEN


def _enqueue_residual_unfreeze(conn: Any, order: dict[str, Any], now: datetime) -> None:
    enqueue_job(
        conn, job_type="PROFIT_SHARE_UNFREEZE",
        dedupe_key=f"split_unfreeze:{order['out_trade_no']}",
        payload={"order_id": int(order["id"])}, run_after=now, now=now, max_attempts=15,
    )


def apply_profit_share_fact_in_tx(
    conn: Any,
    *,
    order_id: int,
    source: str,  # 'WORKER' | 'APPEAL_REVIEW' | 'ADMIN_RECONCILE'
    outcome: str,  # 'SUCCESS' | 'PROCESSING' | 'FAILED' | 'MISMATCH'
    wx_order_id: str,
    detail_id: str,
    reason: str,
    now: datetime,
    job: ClaimedJob | None = None,
    action_logs: list[tuple[str, int, str]] | None = None,
    snap: dict[str, Any] | None = None,
    channel_event_at: datetime | None = None,
    channel_details: dict | None = None,
) -> dict[str, Any]:
    """
    SINGLE shared transactional state machine for ALL profit-sharing external facts (R02 & R03):
    Lock order: orders -> profit_sharing_intents -> refunds -> background_jobs.
    - Terminal Precedence:
      1) Verified external SUCCESS is ALWAYS recorded unconditionally — EVEN IF the worker's
         job lease CAS failed or the intent was CANCELLED/PAUSED/MANUAL_REVIEW! It also
         retroactively books orders.absorbed_commission_fen if a refund already completed.
      2) Once profit_sharing_intents.status == 'SUCCESS', NO stale PROCESSING / FAILED /
         MISMATCH / retry result may EVER regress it!
      3) CANCELLED / UNFROZEN intents are NEVER revived to PROCESSING by stale queries.
    """
    reason = safe_financial_reason(reason)
    order = conn.execute("SELECT * FROM orders WHERE id = %s FOR UPDATE", (order_id,)).fetchone()
    intent = conn.execute(
        "SELECT * FROM profit_sharing_intents WHERE order_id = %s FOR UPDATE",
        (order_id,),
    ).fetchone()
    if order is None or intent is None:
        if job is not None:
            complete_job_in_tx(conn, job, now=now)
        return {"outcome": "MISSING"}

    if action_logs:
        for act, st, body in action_logs:
            _log_split(
                conn,
                order_id=int(order["id"]),
                intent_id=int(intent["id"]),
                out_trade_no=str(order["out_trade_no"]),
                out_order_no=str(intent["out_order_no"]),
                action=act,
                http_status=st,
                response_body=body,
                now=now,
            )

    prev_status = str(intent["status"])
    dedupe_key = f"split:{order['out_trade_no']}"

    # Bind provider IDs under the same order/intent locks as the financial fact.
    # A malformed result must not become initial ID evidence, nor replace it.
    if intent["wx_order_id"] and wx_order_id != intent["wx_order_id"]:
        if wx_order_id and prev_status=="SUCCESS":
            conn.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,reason,created_at)
                SELECT 'SYSTEM',%s,'SPLIT_TERMINAL_ID_CONFLICT','ORDER',%s,'CHANNEL_SPLIT_ID_MISMATCH',%s WHERE NOT EXISTS
                (SELECT 1 FROM audit_events WHERE event_type='SPLIT_TERMINAL_ID_CONFLICT' AND resource_id=%s)""",
                (source,order["out_trade_no"],now,order["out_trade_no"]))
        outcome, reason, wx_order_id = "MISMATCH", "CHANNEL_SPLIT_ID_MISMATCH", ""
    elif outcome == "MISMATCH":
        wx_order_id = ""
    elif outcome in ("SUCCESS","FAILED","PROCESSING") and not wx_order_id:
        outcome, reason = "MISMATCH", "MISSING_CHANNEL_SPLIT_ID"

    # 1) Verified external SUCCESS ALWAYS wins (R02: never drop real payout on stale lease or CANCELLED!)
    if outcome == "SUCCESS":
        conn.execute(
            """
            UPDATE profit_sharing_intents
            SET status = 'SUCCESS',
                request_dispatched = TRUE,
                wx_order_id = COALESCE(NULLIF(%s, ''), wx_order_id),
                wx_detail_id = COALESCE(NULLIF(%s, ''), wx_detail_id),
                receiver_success_at = COALESCE(receiver_success_at, %s),
                channel_event_at = COALESCE(channel_event_at, %s),
                last_error = '',
                updated_at = %s
            WHERE id = %s
            """,
            (wx_order_id, detail_id, now, channel_event_at, now, intent["id"]),
        )
        if channel_details is not None:
            unfreeze_evidence.capture(conn,order,intent,channel_details)
        booked = _reconcile_absorbed_commission_if_refund_completed(conn, order, now)
        if prev_status in ("CANCELLED", "PAUSED", "MANUAL_REVIEW") or booked > 0:
            conn.execute(
                """
                INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
                VALUES ('SYSTEM', %s, 'SPLIT_LATE_SUCCESS_RECONCILED', 'ORDER', %s, %s, %s)
                """,
                (source, order["out_trade_no"], f"prev_status={prev_status},booked_absorbed={booked}", now),
            )
        if job is not None:
            complete_job_in_tx(conn, job, now=now)
        conn.execute(
            "UPDATE background_jobs SET status = 'SUCCEEDED', needs_escalation = FALSE, lease_until = NULL, last_error = '', updated_at = %s WHERE dedupe_key = %s",
            (now, dedupe_key),
        )
        return {"outcome": "SUCCESS", "detail_id": detail_id, "reason": ""}

    # 2) Existing terminal SUCCESS can NEVER be regressed by stale PROCESSING / FAILED / MISMATCH (R03!)
    if prev_status == "SUCCESS":
        if job is not None:
            complete_job_in_tx(conn, job, now=now)
        return {"outcome": "SUCCESS", "detail_id": str(intent["wx_detail_id"] or ""), "idempotent": True}

    # 3) Existing terminal CANCELLED / UNFROZEN cannot be revived back to PROCESSING (R03!)
    if prev_status in ("CANCELLED", "UNFROZEN"):
        if job is not None:
            complete_job_in_tx(conn, job, now=now)
        return {"outcome": prev_status, "detail_id": detail_id, "idempotent": True}

    # 4) Non-terminal PROCESSING
    if outcome == "PROCESSING":
        if job is not None:
            ok, exhausted = reschedule_job_in_tx(
                conn,
                job,
                run_after=now + timedelta(seconds=_backoff_seconds(job.attempts)),
                last_error=reason,
                now=now,
                mark_needs_escalation_on_exhaust=True,
            )
            if not ok:
                return {"outcome": "STALE_LEASE", "detail_id": detail_id, "reason": reason}
            next_intent_status = "MANUAL_REVIEW" if exhausted else "PROCESSING"
            conn.execute(
                """
                UPDATE profit_sharing_intents
                SET status = %s,
                    wx_order_id = COALESCE(NULLIF(%s, ''), wx_order_id),
                    last_error = %s,
                    updated_at = %s
                WHERE id = %s AND status NOT IN ('SUCCESS', 'CANCELLED', 'UNFROZEN')
                """,
                (next_intent_status, wx_order_id, safe_financial_reason(reason), now, intent["id"]),
            )
            if exhausted:
                conn.execute(
                    "UPDATE background_jobs SET needs_escalation = FALSE, updated_at = %s WHERE id = %s",
                    (now, job.id),
                )
                conn.execute(
                    """
                    INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
                    VALUES ('WORKER', %s, 'SPLIT_BUDGET_EXHAUSTED_MANUAL_REVIEW', 'ORDER', %s, %s, %s)
                    """,
                    (job.lease_owner, order["out_trade_no"], safe_financial_reason(reason), now),
                )
            return {"outcome": next_intent_status, "detail_id": detail_id, "reason": reason}
        return {"outcome": "PROCESSING", "detail_id": detail_id, "reason": reason}

    # 5) Verified external receiver CLOSED (FAILED)
    if outcome == "FAILED":
        if job is not None and not complete_job_in_tx(conn, job, now=now):
            return {"outcome": "STALE_LEASE"}
        conn.execute(
            """
            UPDATE profit_sharing_intents
            SET status = 'CANCELLED',
                request_dispatched = FALSE,
                wx_order_id = COALESCE(NULLIF(%s, ''), wx_order_id),
                last_error = %s,
                updated_at = %s
            WHERE id = %s AND status <> 'SUCCESS'
            """,
            (wx_order_id, f"VERIFIED_WX_CLOSED:{reason}"[:500], now, intent["id"]),
        )
        if job is None:
            pause_job_by_dedupe_key(conn, dedupe_key=dedupe_key, reason="VERIFIED_WX_CLOSED", now=now)
        _enqueue_residual_unfreeze(conn, order, now)
        return {"outcome": "CANCELLED", "detail_id": detail_id, "reason": reason}

    # 6) Ambiguous or mismatched data never authorize an independent unfreeze.
    if job is not None:
        if not fail_job_in_tx(conn, job, last_error=reason, now=now):
            return {"outcome": "STALE_LEASE", "detail_id": detail_id, "reason": reason}
    conn.execute(
        """
        UPDATE profit_sharing_intents
        SET status = 'MANUAL_REVIEW',
            wx_order_id = COALESCE(NULLIF(%s, ''), wx_order_id),
            last_error = %s,
            updated_at = %s
        WHERE id = %s AND status <> 'SUCCESS'
        """,
        (wx_order_id, translate_wx_split_error(reason)[:500], now, intent["id"]),
    )
    conn.execute(
        """
        INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
        VALUES ('SYSTEM', %s, 'SPLIT_MANUAL_REVIEW_ALERT', 'ORDER', %s, %s, %s)
        """,
        (job.lease_owner if job else source, order["out_trade_no"], safe_financial_reason(reason), now),
    )
    return {"outcome": outcome, "status": "MANUAL_REVIEW", "detail_id": detail_id, "reason": reason}


def _split_scope_verified(order, intent, cfg, pay_gw):
    if order.get("historical_payment_clock_review"): return False
    remit = (order["payment_appid"], order["payment_mchid"])
    payer_total = order["payer_total_fen"]
    return not (not order["channel_payment_verified"] or not order["paid_at"]
            or not order["transaction_id"] or order["transaction_id"] != intent["transaction_id"]
            or remit != (cfg.wx_appid, cfg.wxpay_mchid)
            or remit != (pay_gw.settings.wx_appid, pay_gw.settings.wxpay_mchid)
            or pay_gw.settings.mock_mode != cfg.mock_mode
            or type(payer_total) is not int or not 0 <= payer_total <= order["amount_fen"])


def _commit_gate_before_split_request(
    pg: PgDatabase,
    cfg: HopeSettings,
    job: ClaimedJob,
    *,
    order_id: int,
    pay_gw: WeChatPayGateway,
    expected_intent_status: str,
    now: datetime,
) -> tuple[bool, str]:
    """
    Fix R02: Phase-B Commit-Gate transaction AFTER read-only query_profitsharing_amounts()
    and IMMEDIATELY BEFORE calling pay_gw.request_profitsharing()!
    Strict lock order: orders -> profit_sharing_intents -> background_jobs.
    Re-verifies job lease, order PAID status, intent status, holds, and ratio cap!
    ONLY if ALL hold does it atomically flip status='PROCESSING', request_dispatched=TRUE!
    """
    with pg.transaction("worker") as conn:
        order = conn.execute("SELECT * FROM orders WHERE id = %s FOR UPDATE", (order_id,)).fetchone()
        intent = conn.execute(
            "SELECT * FROM profit_sharing_intents WHERE order_id = %s FOR UPDATE",
            (order_id,),
        ).fetchone()
        bg = conn.execute("SELECT status, lease_version, lease_until FROM background_jobs WHERE id = %s FOR UPDATE", (job.id,)).fetchone()
        if order is None or intent is None or bg is None:
            return False, "MISSING"
        if (bg["status"] != "RUNNING" or int(bg["lease_version"]) != int(job.lease_version)
                or bg["lease_until"] is None or bg["lease_until"] <= now):
            return False, "STALE_LEASE"
        if intent["status"] in ("SUCCESS", "CANCELLED", "UNFROZEN", "MANUAL_REVIEW"):
            complete_job_in_tx(conn, job, now=now)
            return False, str(intent["status"])
        if intent["status"] != expected_intent_status or order["pay_status"] != "PAID":
            if (intent["status"] == "PENDING" and not intent["request_dispatched"]):
                conn.execute("""UPDATE profit_sharing_intents SET status='PAUSED',
                   last_error='SPLIT_ORDER_AWAITING_REVIEW',updated_at=%s WHERE id=%s""",(now,intent["id"]))
            pause_job_by_dedupe_key(conn, dedupe_key=job.dedupe_key, reason=f"GATE_STATUS_{intent['status']}", now=now)
            return False, "PAUSED"
        if intent["unfreeze_executed"]:
            if fail_job_in_tx(conn, job, last_error="ALREADY_UNFROZEN", now=now):
                conn.execute(
                    "UPDATE profit_sharing_intents SET status = 'MANUAL_REVIEW', last_error = 'ALREADY_UNFROZEN', updated_at = %s WHERE id = %s",
                    (now, intent["id"]),
                )
            return False, "MANUAL_REVIEW"
        if _has_open_financial_holds(conn, order_id):
            conn.execute(
                "UPDATE profit_sharing_intents SET status = 'PAUSED', last_error = 'OPEN_APPEAL_OR_REFUND_HOLD', updated_at = %s WHERE id = %s AND status = 'PENDING'",
                (now, intent["id"]),
            )
            pause_job_by_dedupe_key(conn, dedupe_key=job.dedupe_key, reason="OPEN_APPEAL_OR_REFUND_HOLD", now=now)
            return False, "PAUSED_FOR_HOLD"
        # All three identities must agree: frozen order, service config, and
        # the actual channel gateway. Coupons may reduce the buyer-paid amount.
        if not _split_scope_verified(order,intent,cfg,pay_gw):
            if fail_job_in_tx(conn, job, last_error="SPLIT_ORIGINAL_UNVERIFIED", now=now):
                conn.execute("UPDATE profit_sharing_intents SET status='MANUAL_REVIEW',"
                             "last_error='SPLIT_ORIGINAL_UNVERIFIED',updated_at=%s WHERE id=%s", (now,intent["id"]))
            return False, "MANUAL_REVIEW"
        committed = _compute_committed_refund_fen(conn, order_id)
        can_split, ratio_cap, est_net = compute_split_cap_check(
            int(order["amount_fen"]), cfg, committed_refund_fen=committed,
        )
        if (
            intent["rule_version"] != COMMISSION_RULE_VERSION
            or int(intent["amount_fen"]) != FIXED_COMMISSION_FEN
            or not can_split
        ):
            reason = f"CAP_OR_RULE_VIOLATION:ratio_cap={ratio_cap},estimated_net={est_net}"
            if fail_job_in_tx(conn, job, last_error=reason, now=now):
                conn.execute(
                    "UPDATE profit_sharing_intents SET status = 'MANUAL_REVIEW', last_error = %s, updated_at = %s WHERE id = %s",
                    (reason, now, intent["id"]),
                )
            return False, "MANUAL_REVIEW"

        # Commit-Gate passed! Now (and ONLY now) mark request_dispatched = TRUE right before HTTP dispatch!
        conn.execute(
            """
            UPDATE profit_sharing_intents
            SET status = 'PROCESSING',
                request_dispatched = TRUE,
                attempts = attempts + 1,
                first_requested_at = COALESCE(first_requested_at, %s),
                updated_at = %s
            WHERE id = %s
            """,
            (now, now, intent["id"]),
        )
        return True, "DISPATCH_ALLOWED"


def execute_profit_share_job(
    pg: PgDatabase,
    pay_gw: WeChatPayGateway,
    cfg: HopeSettings,
    clock: Clock,
    job: ClaimedJob,
) -> dict[str, Any]:
    order_id = int(job.payload["order_id"])
    now = clock.now_utc()

    # Phase A: Preparation check (does NOT set request_dispatched=TRUE before balance query!)
    with pg.transaction("worker") as conn:
        order = conn.execute("SELECT * FROM orders WHERE id = %s FOR UPDATE", (order_id,)).fetchone()
        intent = conn.execute(
            "SELECT * FROM profit_sharing_intents WHERE order_id = %s FOR UPDATE",
            (order_id,),
        ).fetchone()
        if order is None or intent is None:
            complete_job_in_tx(conn, job, now=now)
            return {"outcome": "MISSING"}

        if intent["status"] in ("SUCCESS", "CANCELLED", "UNFROZEN", "MANUAL_REVIEW"):
            complete_job_in_tx(conn, job, now=now)
            return {"outcome": intent["status"]}

        in_flight = bool(intent["status"] == "PROCESSING" or intent["request_dispatched"])
        if in_flight and not _split_scope_verified(order,intent,cfg,pay_gw):
            if fail_job_in_tx(conn,job,last_error="SPLIT_ORIGINAL_UNVERIFIED",now=now):
                conn.execute("UPDATE profit_sharing_intents SET status='MANUAL_REVIEW',last_error='SPLIT_ORIGINAL_UNVERIFIED',updated_at=%s WHERE id=%s",(now,intent["id"]))
            return {"outcome":"MANUAL_REVIEW"}


        if not in_flight:
            if intent["status"] == "PAUSED" or order["pay_status"] != "PAID":
                paused = conn.execute(
                    """UPDATE background_jobs
                       SET status='PAUSED',lease_until=NULL,last_error='SPLIT_ORDER_AWAITING_REVIEW',updated_at=%s
                       WHERE id=%s AND status='RUNNING' AND lease_version=%s AND lease_owner=%s AND lease_until>%s""",
                    (now, job.id, job.lease_version, job.lease_owner, now),
                ).rowcount
                if not paused:
                    return {"outcome":"STALE_LEASE"}
                if intent["status"] == "PENDING":
                    conn.execute("""UPDATE profit_sharing_intents SET status='PAUSED',
                         last_error='SPLIT_ORDER_AWAITING_REVIEW',updated_at=%s WHERE id=%s""",
                        (now,intent["id"]))
                return {"outcome": "PAUSED"}

            if now < intent["eligible_at"]:
                reschedule_job_in_tx(conn, job, run_after=intent["eligible_at"], last_error="NOT_YET_ELIGIBLE", now=now)
                return {"outcome": "RESCHEDULED_ELIGIBLE"}

            if intent["unfreeze_executed"]:
                if fail_job_in_tx(conn, job, last_error="ALREADY_UNFROZEN", now=now):
                    conn.execute(
                        "UPDATE profit_sharing_intents SET status = 'MANUAL_REVIEW', last_error = 'ALREADY_UNFROZEN', updated_at = %s WHERE id = %s",
                        (now, intent["id"]),
                    )
                return {"outcome": "MANUAL_REVIEW"}

            if _has_open_financial_holds(conn, order_id):
                conn.execute(
                    "UPDATE profit_sharing_intents SET status = 'PAUSED', last_error = 'OPEN_APPEAL_OR_REFUND_HOLD', updated_at = %s WHERE id = %s",
                    (now, intent["id"]),
                )
                pause_job_by_dedupe_key(conn, dedupe_key=job.dedupe_key, reason="OPEN_APPEAL_OR_REFUND_HOLD", now=now)
                return {"outcome": "PAUSED_FOR_HOLD"}

            completed_refunded = _compute_committed_refund_fen(conn, order_id)
            can_split, ratio_cap, est_net = compute_split_cap_check(
                int(order["amount_fen"]), cfg, committed_refund_fen=completed_refunded,
            )
            if (
                intent["rule_version"] != COMMISSION_RULE_VERSION
                or int(intent["amount_fen"]) != FIXED_COMMISSION_FEN
                or not can_split
            ):
                reason = f"CAP_OR_RULE_VIOLATION:ratio_cap={ratio_cap},estimated_net={est_net}"
                if fail_job_in_tx(conn, job, last_error=reason, now=now):
                    conn.execute(
                        "UPDATE profit_sharing_intents SET status = 'MANUAL_REVIEW', last_error = %s, updated_at = %s WHERE id = %s",
                        (reason, now, intent["id"]),
                    )
                return {"outcome": "MANUAL_REVIEW", "reason": reason}

        snap = {
            "order_id": int(order["id"]),
            "intent_id": int(intent["id"]),
            "out_trade_no": str(order["out_trade_no"]),
            "transaction_id": str(intent["transaction_id"]),
            "out_order_no": str(intent["out_order_no"]),
            "receiver_openid": str(intent["receiver_openid"]),
            "amount_fen": int(intent["amount_fen"]),
            "in_flight": in_flight,
        }

    action_logs: list[tuple[str, int, str]] = []
    try:
        if snap["in_flight"]:
            res = pay_gw.query_profitsharing(
                transaction_id=snap["transaction_id"],
                out_order_no=snap["out_order_no"],
            )
            action_logs.append(("QUERY", res.http_status, res.raw_body))
            if res.http_status == 404 and str(res.data.get("code", "")).upper() == "RESOURCE_NOT_EXISTS":
                if job.payload.get("reconcile_dispatched_hold") or order["anomaly_reason"]=="REFUND_FACT_OVERCOMMITTED_MANUAL_REVIEW":
                    # A post-hold recovery is not a new dispatch authority.
                    # An absent record and aggregate balance do not identify
                    # whether the original receiver was paid.
                    return _retry_or_escalate_split(pg,job,snap,action_logs,
                                                    "ORIGINAL_SPLIT_STILL_UNCONFIRMED",clock)
                amt_res = pay_gw.query_profitsharing_amounts(transaction_id=snap["transaction_id"])
                action_logs.append(("QUERY_AMOUNTS", amt_res.http_status, amt_res.raw_body))
                if not _is_verified_unsplit_amount(amt_res, snap["transaction_id"]):
                    return _retry_or_escalate_split(
                        pg, job, snap, action_logs, f"UNSPLIT_AMOUNT_UNKNOWN:HTTP_{amt_res.http_status}", clock
                    )
                unsplit = int(amt_res.data["unsplit_amount"])
                if unsplit < FIXED_COMMISSION_FEN:
                    return _mark_manual_review(
                        pg, job, snap, action_logs, f"INSUFFICIENT_UNSPLIT_AMOUNT:{unsplit}", clock
                    )
                # Phase B Commit-Gate before re-sending!
                allowed, gate_outcome = _commit_gate_before_split_request(
                    pg, cfg, job, pay_gw=pay_gw, order_id=snap["order_id"], expected_intent_status="PROCESSING", now=clock.now_utc()
                )
                if not allowed:
                    return {"outcome": gate_outcome}
                res = pay_gw.request_profitsharing(
                    transaction_id=snap["transaction_id"],
                    out_order_no=snap["out_order_no"],
                    receiver_openid=snap["receiver_openid"],
                    amount_fen=FIXED_COMMISSION_FEN,
                    description="HOPE跨年愿望推广佣金",
                )
                action_logs.append(("REQUEST", res.http_status, res.raw_body))
        else:
            # Phase A read-only balance check while intent is still PENDING (request_dispatched=FALSE)!
            amt_res = pay_gw.query_profitsharing_amounts(transaction_id=snap["transaction_id"])
            action_logs.append(("QUERY_AMOUNTS", amt_res.http_status, amt_res.raw_body))
            if not _is_verified_unsplit_amount(amt_res, snap["transaction_id"]):
                return _retry_or_escalate_split(
                    pg, job, snap, action_logs, f"UNSPLIT_AMOUNT_UNKNOWN:HTTP_{amt_res.http_status}", clock
                )
            unsplit = int(amt_res.data["unsplit_amount"])
            if unsplit < FIXED_COMMISSION_FEN:
                return _mark_manual_review(
                    pg, job, snap, action_logs, f"INSUFFICIENT_UNSPLIT_AMOUNT:{unsplit}", clock
                )
            # Phase B Commit-Gate: re-verify lease, PAID, PENDING, no holds & ratio cap RIGHT before dispatch!
            allowed, gate_outcome = _commit_gate_before_split_request(
                pg, cfg, job, pay_gw=pay_gw, order_id=snap["order_id"], expected_intent_status="PENDING", now=clock.now_utc()
            )
            if not allowed:
                return {"outcome": gate_outcome}
            res = pay_gw.request_profitsharing(
                transaction_id=snap["transaction_id"],
                out_order_no=snap["out_order_no"],
                receiver_openid=snap["receiver_openid"],
                amount_fen=FIXED_COMMISSION_FEN,
                description="HOPE跨年愿望推广佣金",
            )
            action_logs.append(("REQUEST", res.http_status, res.raw_body))
    except WeChatPayError as exc:
        action_logs.append(("ERROR", exc.status_code, "{}"))
        return _retry_or_escalate_split(pg, job, snap, action_logs, "PROVIDER_ERROR", clock)

    now_done = clock.now_utc()
    if res.http_status not in (200, 201):
        code = str(res.data.get("code", "")).upper()
        if code in RETRYABLE_WX_CODES or res.http_status >= 500 or res.http_status == 429:
            return _retry_or_escalate_split(pg, job, snap, action_logs, safe_financial_reason(code), clock)
        return _mark_manual_review(pg, job, snap, action_logs, safe_financial_reason(code), clock)

    outcome, detail_id, wx_order_id, reason = _verify_receiver_success(
        res.data,
        expected_tx_id=snap["transaction_id"],
        expected_out_order_no=snap["out_order_no"],
        expected_openid=snap["receiver_openid"],
        expected_amount=FIXED_COMMISSION_FEN,
    )

    with pg.transaction("worker") as conn:
        return apply_profit_share_fact_in_tx(
            conn,
            order_id=snap["order_id"],
            source="WORKER",
            outcome=outcome,
            wx_order_id=wx_order_id,
            detail_id=detail_id,
            reason=reason,
            now=now_done,
            job=job,
            action_logs=action_logs,
            snap=snap,
            channel_details=res.data,
            channel_event_at=_receiver_event_time(res.data, detail_id, snap["receiver_openid"]) if outcome == "SUCCESS" else None,
        )


def _apply_residual_terminal(conn, order, intent, result: PayResult, *, now: datetime) -> str | None:
    """Persist terminal facts only once; callers hold order then intent."""
    if not _unfreeze_pending(intent):
        return None
    finding = unfreeze_evidence.residual_finality(order, intent, result.http_status, result.data)
    if finding == "SUCCESS":
        unfreeze_evidence.capture(conn, order, intent, result.data, residual=True)
        conn.execute("""UPDATE profit_sharing_intents SET unfreeze_executed=TRUE,
            status=CASE WHEN status='CANCELLED' THEN 'UNFROZEN' ELSE status END,
            updated_at=%s WHERE id=%s""", (now, intent["id"]))
        return "UNFROZEN"
    if finding == "CLOSED":
        conn.execute("""UPDATE profit_sharing_intents SET unfreeze_channel_closed_at=%s,
                        updated_at=%s WHERE id=%s""", (now, now, intent["id"]))
        return "UNFREEZE_CLOSED"
    return None


def execute_residual_unfreeze_job(
    pg: PgDatabase, pay_gw: WeChatPayGateway, clock: Clock, job: ClaimedJob,
) -> dict[str, Any]:
    """Close out residual balance only after a definitive, non-paying split.

    A provider success for this operation requires the matching merchant’s
    successful detail. An empty balance does not constitute that evidence.
    """
    order_id = int(job.payload["order_id"])

    def locked(conn: Any) -> tuple[Any, Any]:
        order = conn.execute("SELECT * FROM orders WHERE id = %s FOR UPDATE", (order_id,)).fetchone()
        intent = conn.execute(
            "SELECT * FROM profit_sharing_intents WHERE order_id = %s FOR UPDATE", (order_id,),
        ).fetchone()
        return order, intent

    def eligible(order: Any, intent: Any) -> bool:
        return bool(
            order and intent and order["transaction_id"] and order["payment_mchid"]
            and order["transaction_id"] == intent["transaction_id"]
            and order["pay_status"] in ("PAID", "REFUNDED")
            and intent["status"] == "CANCELLED"
            and not intent["request_dispatched"] and not intent["unfreeze_executed"]
            and intent["unfreeze_channel_closed_at"] is None
            and (intent["last_error"].startswith("VERIFIED_WX_CLOSED:")
                 or (intent["last_error"] == "FULL_REFUND_COMPLETED" and order["pay_status"] == "REFUNDED"))
        )

    def reconcile(conn: Any, reason: str, *, wait_seconds: int | None = None) -> dict[str, Any]:
        now = clock.now_utc()
        ok, exhausted = reschedule_job_in_tx(
            conn, job, run_after=now + timedelta(seconds=wait_seconds or _backoff_seconds(job.attempts)),
            last_error=reason, now=now,
        )
        if ok and exhausted:
            conn.execute(
                """INSERT INTO audit_events
                    (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
                    VALUES ('WORKER', %s, 'SPLIT_RESIDUAL_MANUAL_REVIEW', 'ORDER', %s, %s, %s)""",
                (job.lease_owner, str(order_id), reason, now),
            )
        return {"outcome": "STALE_LEASE" if not ok else ("MANUAL_REVIEW" if exhausted else "RETRY")}

    with pg.transaction("worker") as conn:
        order, intent = locked(conn)
        if not eligible(order, intent) and not (order and _unfreeze_pending(intent)):
            complete_job_in_tx(conn, job, now=clock.now_utc())
            return {"outcome": "NOT_ELIGIBLE"}
        try:
            _require_original_paid_order(order, pg.settings, pay_gw)
        except HTTPException:
            return reconcile(conn, "UNFREEZE_CHANNEL_RESULT_UNKNOWN")
        dispatch_allowed = eligible(order, intent)
        tx = intent["transaction_id"]
        out_no = intent["unfreeze_out_order_no"] or f"UF_{order['out_trade_no']}"
        was_dispatched = bool(intent["unfreeze_out_order_no"])

    logs: list[tuple[str, PayResult]] = []
    reason = "UNFREEZE_CHANNEL_RESULT_UNKNOWN"
    result: PayResult | None = None
    no_balance = False
    try:
        result = pay_gw.query_profitsharing(transaction_id=tx, out_order_no=out_no)
        logs.append(("UNFREEZE_QUERY", result))
        if result.http_status == 404 and isinstance(result.data, dict) and result.data.get("code") == "RESOURCE_NOT_EXISTS":
            amounts = pay_gw.query_profitsharing_amounts(transaction_id=tx)
            logs.append(("UNFREEZE_QUERY_AMOUNTS", amounts))
            balance = amounts.data.get("unsplit_amount")
            if _is_verified_unsplit_amount(amounts, tx):
                if balance == 0 and not was_dispatched:
                    no_balance = True
                elif balance > 0 and dispatch_allowed:
                    # Recheck local eligibility and the lease immediately before
                    # dispatch. Persist the same WeChat idempotency key on retries.
                    with pg.transaction("worker") as conn:
                        order, intent = locked(conn)
                        if not eligible(order, intent):
                            if order and _unfreeze_pending(intent):
                                return reconcile(conn, "UNFREEZE_QUERY_ONLY")
                            complete_job_in_tx(conn, job, now=clock.now_utc())
                            return {"outcome": "NOT_ELIGIBLE"}
                        try:
                            _require_original_paid_order(order, pg.settings, pay_gw)
                        except HTTPException:
                            return reconcile(conn, reason)
                        if (order["transaction_id"] != tx or intent["transaction_id"] != tx
                                or intent["unfreeze_out_order_no"] not in (None, out_no)):
                            return reconcile(conn, reason)
                        # First dispatch yields to an open appeal. Once this exact
                        # key reserves the outbound lane, a later unapproved
                        # appeal cannot strand both workflows: a definitive
                        # absence allows the same idempotent request again, but
                        # an actual refund reservation always blocks re-send.
                        held = (
                            _has_open_refund(conn, order_id) if intent["unfreeze_out_order_no"]
                            else _has_open_financial_holds(conn, order_id)
                        )
                        if held:
                            return reconcile(conn, "UNFREEZE_WAITING_FOR_FINANCIAL_HOLD", wait_seconds=1800)
                        bg = conn.execute(
                            "SELECT status,lease_owner,lease_version,lease_until FROM background_jobs WHERE id=%s FOR UPDATE",
                            (job.id,),
                        ).fetchone()
                        now = clock.now_utc()
                        if (
                            not bg or bg["status"] != "RUNNING" or bg["lease_owner"]!=job.lease_owner or bg["lease_version"] != job.lease_version
                            or not bg["lease_until"] or bg["lease_until"] <= now
                        ):
                            return {"outcome": "STALE_LEASE"}
                        # Refresh this still-owned lease before the single bounded
                        # channel operation; never revive an expired/foreign lease.
                        conn.execute("UPDATE background_jobs SET lease_until=GREATEST(lease_until,%s) WHERE id=%s",
                                     (now+timedelta(seconds=60), job.id))
                        conn.execute(
                            "UPDATE profit_sharing_intents SET unfreeze_out_order_no = %s, updated_at = %s WHERE id = %s",
                            (out_no, now, intent["id"]),
                        )
                    result = pay_gw.unfreeze_order(transaction_id=tx, out_order_no=out_no)
                    logs.append(("UNFREEZE_REQUEST", result))
    except WeChatPayError:
        pass

    with pg.transaction("worker") as conn:
        order, intent = locked(conn)
        if order is None or intent is None:
            complete_job_in_tx(conn, job, now=clock.now_utc())
            return {"outcome": "MISSING"}
        now = clock.now_utc()
        for action, res in logs:
            _log_split(conn, order_id=order_id, intent_id=intent["id"], out_trade_no=order["out_trade_no"],
                       out_order_no=out_no, action=action, http_status=res.http_status,
                       response_body=res.raw_body, now=now)
        try:
            _require_original_paid_order(order, pg.settings, pay_gw)
        except HTTPException:
            return reconcile(conn, reason)
        outcome = None
        if result is not None and intent["unfreeze_out_order_no"] == out_no:
            outcome = _apply_residual_terminal(conn, order, intent, result, now=now)
        if outcome:
            event, evidence = (
                ("SPLIT_RESIDUAL_UNFROZEN", "Merchant receiver success detail verified")
                if outcome == "UNFROZEN"
                else ("SPLIT_RESIDUAL_MANUAL_REVIEW", UNFREEZE_VERIFIED_CLOSED)
            )
            conn.execute("""INSERT INTO audit_events
                (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
                VALUES ('WORKER', %s, %s, 'ORDER', %s, %s, %s)""",
                (job.lease_owner, event, order["out_trade_no"], evidence, now))
            complete_job_in_tx(conn, job, now=now)
            return {"outcome": outcome}
        if (no_balance and eligible(order, intent) and not intent["unfreeze_out_order_no"]
                and order["transaction_id"] == intent["transaction_id"] == tx):
            complete_job_in_tx(conn, job, now=now)
            return {"outcome": "NO_RESIDUAL"}
        if not eligible(order, intent) and not _unfreeze_pending(intent):
            complete_job_in_tx(conn, job, now=now)
            return {"outcome": "NOT_ELIGIBLE"}
        return reconcile(conn, reason)


def _retry_or_escalate_split(
    pg: PgDatabase,
    job: ClaimedJob,
    snap: dict[str, Any],
    action_logs: list[tuple[str, int, str]],
    reason: str,
    clock: Clock,
) -> dict[str, Any]:
    reason = safe_financial_reason(reason)
    now_err = clock.now_utc()
    exhausted = False
    with pg.transaction("worker") as conn:
        order = conn.execute("SELECT id FROM orders WHERE id = %s FOR UPDATE", (snap["order_id"],)).fetchone()
        intent = conn.execute(
            "SELECT id, status FROM profit_sharing_intents WHERE id = %s FOR UPDATE", (snap["intent_id"],)
        ).fetchone()
        for act, st, body in action_logs:
            _log_split(
                conn,
                order_id=snap["order_id"],
                intent_id=snap["intent_id"],
                out_trade_no=snap["out_trade_no"],
                out_order_no=snap["out_order_no"],
                action=act,
                http_status=st,
                response_body=body,
                now=now_err,
            )
        if intent and intent["status"] in ("SUCCESS", "CANCELLED", "UNFROZEN"):
            complete_job_in_tx(conn, job, now=now_err)
            return {"outcome": str(intent["status"])}
        ok, exhausted = reschedule_job_in_tx(
            conn,
            job,
            run_after=now_err + timedelta(seconds=_backoff_seconds(job.attempts)),
            last_error=reason,
            now=now_err,
            mark_needs_escalation_on_exhaust=True,
        )
        if ok and order and intent:
            if exhausted:
                conn.execute(
                    "UPDATE profit_sharing_intents SET status = 'MANUAL_REVIEW', last_error = %s, updated_at = %s WHERE id = %s AND status NOT IN ('SUCCESS', 'CANCELLED', 'UNFROZEN')",
                    (translate_wx_split_error(reason)[:500], now_err, snap["intent_id"]),
                )
                conn.execute(
                    "UPDATE background_jobs SET needs_escalation = FALSE, updated_at = %s WHERE id = %s",
                    (now_err, job.id),
                )
                conn.execute(
                    """
                    INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
                    VALUES ('WORKER', %s, 'SPLIT_BUDGET_EXHAUSTED_MANUAL_REVIEW', 'ORDER', %s, %s, %s)
                    """,
                    (job.lease_owner, snap["out_trade_no"], safe_financial_reason(reason), now_err),
                )
            else:
                conn.execute(
                    "UPDATE profit_sharing_intents SET last_error = %s, updated_at = %s WHERE id = %s AND status NOT IN ('SUCCESS', 'CANCELLED', 'UNFROZEN')",
                    (translate_wx_split_error(reason)[:500], now_err, snap["intent_id"]),
                )
    return {"outcome": "MANUAL_REVIEW" if exhausted else "RETRY", "error": reason}


def _mark_manual_review(
    pg: PgDatabase,
    job: ClaimedJob,
    snap: dict[str, Any],
    action_logs: list[tuple[str, int, str]],
    reason: str,
    clock: Clock,
) -> dict[str, Any]:
    reason = safe_financial_reason(reason)
    now = clock.now_utc()
    with pg.transaction("worker") as conn:
        result = apply_profit_share_fact_in_tx(
            conn,
            order_id=snap["order_id"],
            source="WORKER",
            outcome="MISMATCH",
            wx_order_id="",
            detail_id="",
            reason=reason,
            now=now,
            job=job,
            action_logs=action_logs,
            snap=snap,
        )
        if result.get("outcome") == "MISMATCH":
            result["outcome"] = "MANUAL_REVIEW"
        return result


# ---------------- After-Sales Appeals & Shared Refund Fact Processor ----------------


def submit_after_sales_appeal(
    pg: PgDatabase,
    clock: Clock,
    *,
    order_out_trade_no: str,
    appellant_user_id: int,
    reason_code: str,
    reason_detail: str,
    evidence: list[str] | None = None,
    existing_conn: Any = None,
) -> dict[str, Any]:
    if evidence is not None and (len(evidence) > 8 or any(not isinstance(x,str) or len(x)>500 for x in evidence)):
        raise HTTPException(422, "证据最多 8 条，每条最多 500 字")
    reason_code = reason_code.strip()[:40] or "OTHER"
    late_delivery = reason_code == "REQUEST_LATE_FULFILLMENT"
    now = clock.now_utc()
    reason_detail = reason_detail.strip()
    if not reason_detail:
        raise HTTPException(400, "请填写申诉说明")

    with (nullcontext(existing_conn) if existing_conn is not None else pg.transaction("api")) as conn:
        order = conn.execute(
            "SELECT * FROM orders WHERE out_trade_no = %s FOR UPDATE",
            (order_out_trade_no,),
        ).fetchone()
        if order is None:
            raise HTTPException(404, "订单不存在")
        if len(reason_detail) > 300:
            raise HTTPException(400, "申诉说明最多 300 字")
        if int(order["buyer_user_id"]) != int(appellant_user_id):
            raise HTTPException(403, "仅订单付款人可发起售后申诉")
        if order["pay_status"] not in ("PAID", "ANOMALY_REVIEW", "REFUNDED"):
            raise HTTPException(400, "当前订单状态暂不支持售后申诉")

        if reason_code == "REQUEST_LATE_FULFILLMENT":
            if order["pay_status"] != "ANOMALY_REVIEW" or order["anomaly_reason"] != "PAYMENT_AFTER_LOCAL_CLOSE" or not order["channel_payment_verified"] or order["profit_sharing_enabled"]:
                raise HTTPException(409, "此单不可申请补发；可提交普通售后核实")
        # The order lock and the shared case status set cover both direct and
        # support-page requests, including an approved refund still in flight.
        existing = conn.execute(
            """SELECT * FROM after_sales_appeals WHERE order_id=%s AND appellant_user_id=%s
               AND status=ANY(%s) ORDER BY id DESC LIMIT 1""",
            (order["id"], appellant_user_id, list(OPEN_APPEAL_STATUSES)),
        ).fetchone()
        if existing:
            if existing["reason_code"]=="OPERATOR_REFUND":
                raise HTTPException(409,"原单已有商家退款，请先查看退款进度")
            existing_delivery = existing["reason_code"] == "REQUEST_LATE_FULFILLMENT"
            if existing_delivery != late_delivery:
                raise HTTPException(409,"已有售后在处理中；请在原工单继续，不要重复申请")
            return _serialize_appeal(existing)
        recent = conn.execute("""SELECT count(*) AS n FROM after_sales_appeals
                               WHERE order_id=%s AND created_at>%s""",
                              (order["id"], now-timedelta(hours=24))).fetchone()["n"]
        if recent >= 5:
            raise HTTPException(429,"这笔订单今日已提交多次售后，请通过原工单继续沟通")
        paid_ref = None if order.get("historical_payment_clock_review") else order["paid_at"]
        exceeds_365 = bool(paid_ref is not None and (now - paid_ref) > timedelta(days=365))
        appeal_no = f"AP{now.strftime('%Y%m%d%H%M%S')}{secrets.token_hex(4).upper()}"

        intent = conn.execute(
            "SELECT id, status FROM profit_sharing_intents WHERE order_id = %s FOR UPDATE",
            (order["id"],),
        ).fetchone()
        if intent and intent["status"] == "PENDING":
            conn.execute(
                "UPDATE profit_sharing_intents SET status = 'PAUSED', last_error = %s, updated_at = %s WHERE id = %s",
                (f"APPEAL_PAUSED:{appeal_no}", now, intent["id"]),
            )
            pause_job_by_dedupe_key(
                conn,
                dedupe_key=f"split:{order['out_trade_no']}",
                reason=f"APPEAL_PAUSED:{appeal_no}",
                now=now,
            )

        row = conn.execute(
            """
            INSERT INTO after_sales_appeals (
                appeal_no, order_id, appellant_user_id, reason_code, reason_detail,
                evidence_json, status, exceeds_365_days, created_at, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s::jsonb, 'SUBMITTED', %s, %s, %s)
            RETURNING *
            """,
            (
                appeal_no,
                order["id"],
                appellant_user_id,
                reason_code,
                reason_detail[:1000],
                json.dumps(evidence or [], ensure_ascii=False),
                exceeds_365,
                now,
                now,
            ),
        ).fetchone()
        assert row is not None
        return _serialize_appeal(row)


def _resume_split_after_hold_cleared(
    conn: Any,
    order: dict[str, Any],
    cfg: HopeSettings | None,
    now: datetime,
) -> None:
    """Fix I07: Only resume PAUSED split when ZERO open appeals AND ZERO in-flight/unknown refunds remain!"""
    intent = conn.execute(
        "SELECT * FROM profit_sharing_intents WHERE order_id = %s FOR UPDATE",
        (order["id"],),
    ).fetchone()
    if not intent:
        return
    if intent["request_dispatched"]:
        # A hold can pause the original job after dispatch. Do not create a
        # fresh split, change the recipient, or reset a terminal/manual job.
        # The original PROCESSING intent is queried before any other action.
        if intent["status"] == "PROCESSING" and not _has_open_financial_holds(conn, int(order["id"])):
            conn.execute("""UPDATE background_jobs SET status='PENDING',run_after=%s,
                lease_owner='',lease_until=NULL,last_error='',updated_at=%s,
                max_attempts=GREATEST(max_attempts, attempts+5),
                payload_json=payload_json||'{"reconcile_dispatched_hold":true}'::jsonb
                WHERE job_type='PROFIT_SHARE' AND dedupe_key=%s AND status='PAUSED'
                AND last_error='OPEN_APPEAL_OR_REFUND_HOLD'""",
                (now, now, f"split:{order['out_trade_no']}"))
        return
    if _has_open_financial_holds(conn, int(order["id"])):
        return
    settled=conn.execute("""SELECT COALESCE(sum(actual_refund_fen),0) AS total FROM refunds
        WHERE order_id=%s AND ((status='SUCCESS' AND attribution_verified_at IS NOT NULL)
        OR (status='MANUAL_COMPLETED' AND succeeded_at IS NOT NULL))""",(order["id"],)).fetchone()["total"]
    if (settled>=order["amount_fen"] and not intent["receiver_success_at"] and not intent["unfreeze_executed"]
            and intent["status"] in ("PENDING","PAUSED","MANUAL_REVIEW","CANCELLED")):
        conn.execute("UPDATE profit_sharing_intents SET status='CANCELLED',last_error='FULL_REFUND_COMPLETED',updated_at=%s WHERE id=%s",(now,intent["id"]))
        _enqueue_residual_unfreeze(conn,order,now)
        return
    # Existing installations may contain intents prematurely cancelled by the
    # old approval path. Only its explicitly tagged, never-dispatched rows qualify.
    if intent["status"] != "PAUSED" and not (
        (intent["status"], intent["last_error"]) in {
            ("CANCELLED", "FULL_REFUND_APPROVED"),
            ("MANUAL_REVIEW", "PARTIAL_REFUND_CAP_INSUFFICIENT"),
            ("MANUAL_REVIEW", "PARTIAL_REFUND_REMAINING_BELOW_CAP"),
        }
    ):
        return
    committed = _compute_committed_refund_fen(conn, int(order["id"]))
    remaining = int(order["amount_fen"]) - committed
    can_split = cfg is not None and compute_split_cap_check(
        int(order["amount_fen"]), cfg, committed_refund_fen=committed,
    )[0]
    if remaining<=0:
        return  # A reservation is not proof of settlement.
    if can_split and order["pay_status"] == "PAID":
        conn.execute(
            "UPDATE profit_sharing_intents SET status = 'PENDING', last_error = '', updated_at = %s WHERE id = %s",
            (now, intent["id"]),
        )
        enqueue_job(
            conn,
            job_type="PROFIT_SHARE",
            dedupe_key=f"split:{order['out_trade_no']}",
            payload={"order_id": int(order["id"]), "out_trade_no": order["out_trade_no"]},
            run_after=max(now, intent["eligible_at"]),
            now=now,
            reset_if_cancelled=True,
            extend_attempts_on_resume=5,
        )
    else:
        conn.execute(
            "UPDATE profit_sharing_intents SET status = 'MANUAL_REVIEW', last_error = 'PARTIAL_REFUND_REMAINING_BELOW_CAP', updated_at = %s WHERE id = %s",
            (now, intent["id"]),
        )


def _record_order_absorbed_commission_if_split_succeeded(
    conn: Any,
    order: dict[str, Any],
    refund_id: int,
    now: datetime,
) -> int:
    """Fix I07: Record absorbed ¥300 commission ONLY on actual finalized refund, once per order!"""
    intent = conn.execute(
        "SELECT status FROM profit_sharing_intents WHERE order_id = %s",
        (order["id"],),
    ).fetchone()
    split_ok = bool(intent and intent["status"] == "SUCCESS")
    if not split_ok:
        return 0
    if int(order.get("absorbed_commission_fen") or 0) == 0:
        conn.execute(
            "UPDATE orders SET absorbed_commission_fen = %s, updated_at = %s WHERE id = %s",
            (FIXED_COMMISSION_FEN, now, order["id"]),
        )
        conn.execute(
            "UPDATE refunds SET split_already_succeeded = TRUE, company_absorbed_commission_fen = %s, updated_at = %s WHERE id = %s",
            (FIXED_COMMISSION_FEN, now, refund_id),
        )
        return FIXED_COMMISSION_FEN
    return 0


def _schedule_slow_refund_reconcile(
    conn: Any,
    *,
    refund_id: int,
    out_refund_no: str,
    now: datetime,
    delay_hours: int = 6,
) -> None:
    """Fix R05: Schedule persistent low-frequency slow reconciliation so UNKNOWN refunds NEVER stall permanently!"""
    enqueue_job(
        conn,
        job_type="REFUND_RECONCILE_SLOW",
        dedupe_key=f"refund_slow:{out_refund_no}",
        payload={"refund_id": refund_id, "out_refund_no": out_refund_no},
        run_after=now + timedelta(hours=delay_hours),
        now=now,
        max_attempts=28,
        reset_if_cancelled=True,
        allow_reopen_failed=True,
        extend_attempts_on_resume=7,
    )


def _reschedule_refund_job_in_tx(
    conn: Any, job: ClaimedJob, ref: dict[str, Any], *, reason: str, now: datetime, delay_seconds: int,
) -> tuple[bool, bool]:
    """Caller holds orders -> refunds. Retirement, follow-up and alert are committed together."""
    ok, exhausted = reschedule_job_in_tx(
        conn, job, run_after=now + timedelta(seconds=delay_seconds), last_error=reason, now=now,
        mark_needs_escalation_on_exhaust=True,
    )
    if not ok or not exhausted:
        return ok, exhausted
    if job.job_type == "REFUND_EXECUTE":
        _schedule_slow_refund_reconcile(
            conn, refund_id=int(ref["id"]), out_refund_no=str(ref["out_refund_no"]), now=now,
        )
        event = "REFUND_FAST_POLL_EXHAUSTED_SLOW_SCHEDULED"
    else:
        event = "REFUND_SLOW_POLL_EXHAUSTED_MANUAL_ALERT"
    conn.execute(
        """
        INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
        VALUES ('WORKER', %s, %s, 'REFUND', %s, %s, %s)
        """,
        (job.lease_owner, event, ref["out_refund_no"], safe_financial_reason(reason), now),
    )
    # The enclosing transaction also changes the business row. A crash before
    # commit rolls all of this back; a top-level worker crash keeps the durable flag.
    conn.execute(
        "UPDATE background_jobs SET needs_escalation = FALSE WHERE id = %s AND lease_version = %s AND status = 'FAILED'",
        (job.id, job.lease_version),
    )
    return ok, exhausted


def _validate_refund_attribution(
    *,
    source: str,
    norm_status: str,
    order: dict[str, Any],
    ref: dict[str, Any],
    cfg: HopeSettings | None,
    wx_mchid: str,
    wx_refund_id: str,
    wx_out_refund_no: str,
    wx_tx_id: str,
    wx_out_trade_no: str,
    wx_currency: str,
    wx_total_fen: int | None,
    wx_refund_fen: int | None,
) -> list[str]:
    """
    Fix I02: Validate attribution & contract fields across ALL terminal statuses (SUCCESS, CLOSED, ABNORMAL)!
    Prevents spoofed/incomplete CLOSED/ABNORMAL payloads from releasing refund reservation!
    """
    mismatches: list[str] = []
    if source == "NOTIFY":
        if not wx_mchid or wx_mchid != str(order["payment_mchid"]):
            mismatches.append(f"MCHID_MISMATCH:{wx_mchid or 'MISSING'}")
    if ref["channel"] != "WECHAT_API":
        mismatches.append("REFUND_CHANNEL_MISMATCH")
    if not wx_out_refund_no or wx_out_refund_no != str(ref["out_refund_no"]):
        mismatches.append(f"OUT_REFUND_NO_MISMATCH:{wx_out_refund_no or 'MISSING'}")
    if not wx_out_trade_no or wx_out_trade_no != str(order["out_trade_no"]):
        mismatches.append(f"OUT_TRADE_NO_MISMATCH:{wx_out_trade_no or 'MISSING'}")
    if order["transaction_id"] and (not wx_tx_id or wx_tx_id != str(order["transaction_id"])):
        mismatches.append(f"TX_MISMATCH:{wx_tx_id or 'MISSING'}")
    if not wx_refund_id:
        mismatches.append("MISSING_WX_REFUND_ID")
    elif ref.get("attribution_verified_at") and ref["wx_refund_id"] and wx_refund_id != str(ref["wx_refund_id"]):
        mismatches.append("WX_REFUND_ID_MISMATCH")
    if not isinstance(wx_total_fen, int) or isinstance(wx_total_fen, bool) or wx_total_fen != int(order["amount_fen"]):
        mismatches.append(f"ORDER_TOTAL_MISMATCH:{wx_total_fen}!={order['amount_fen']}")

    if source == "QUERY":
        if wx_currency != "CNY":
            mismatches.append(f"CURRENCY_MISMATCH:{wx_currency or 'MISSING'}")
    else:
        if str(order["currency"]).upper() != "CNY" or (wx_currency and wx_currency != "CNY"):
            mismatches.append(f"CURRENCY_MISMATCH:{wx_currency or order['currency']}")
    if not isinstance(wx_refund_fen, int) or isinstance(wx_refund_fen, bool) or wx_refund_fen <= 0:
        mismatches.append(f"REFUND_AMOUNT_MISSING_OR_ZERO:{wx_refund_fen}")
    elif wx_refund_fen > int(ref["requested_fen"]):
        mismatches.append(f"REFUND_AMOUNT_EXCEEDS_REQUESTED:{wx_refund_fen}>{ref['requested_fen']}")
    elif norm_status != "SUCCESS" and wx_refund_fen != int(ref["requested_fen"]):
        mismatches.append("REFUND_AMOUNT_MISMATCH")
    if norm_status not in ("SUCCESS", "PROCESSING", "CLOSED", "ABNORMAL"):
        mismatches.append("UNKNOWN_WX_REFUND_STATUS")
    return mismatches


def apply_refund_fact_in_tx(
    conn: Any,
    *,
    refund_id: int,
    source: str,  # 'NOTIFY' | 'QUERY' | 'ADMIN_RECONCILE'
    wx_status: str,
    wx_refund_id: str,
    wx_out_refund_no: str,
    wx_tx_id: str,
    wx_out_trade_no: str,
    wx_currency: str,
    wx_total_fen: int | None,
    wx_refund_fen: int | None,
    raw_body: str,
    cfg: HopeSettings | None,
    now: datetime,
    job: ClaimedJob | None = None,
    wx_mchid: str = "",
    channel_event_at: datetime | None = None,
    channel_customer_refund_fen: int | None = None,
) -> dict[str, Any]:
    """
    SINGLE shared transactional state machine for ALL refund facts (NOTIFY / QUERY / ADMIN_RECONCILE).
    Fixes C01–C04, R03, R05, I02, I07:
    - Terminal Precedence (R03):
      * SUCCESS / MANUAL_COMPLETED NEVER regresses!
      * Verified CLOSED NEVER regresses back to PROCESSING / UNKNOWN_PENDING_QUERY (prevents reservation resurrection!).
      * SHORT_REFUND_REVIEW NEVER regresses back to PROCESSING!
    - Full attribution verification across SUCCESS, CLOSED, and ABNORMAL (I02), including mchid/out_trade_no/total!
    - Lease CAS runs BEFORE mutating refund rows on mismatch/non-success worker writes (I02)!
    - Budget exhaustion / mismatch ALWAYS schedules/reopens slow reconciliation (R05)!
    """
    ref_meta = conn.execute("SELECT order_id FROM refunds WHERE id = %s", (refund_id,)).fetchone()
    if ref_meta is None:
        if job is not None:
            complete_job_in_tx(conn, job, now=now)
        return {"outcome": "MISSING"}

    # Strict lock order: orders -> refunds -> after_sales_appeals -> profit_sharing_intents -> background_jobs
    order = conn.execute("SELECT * FROM orders WHERE id = %s FOR UPDATE", (ref_meta["order_id"],)).fetchone()
    ref = conn.execute("SELECT * FROM refunds WHERE id = %s FOR UPDATE", (refund_id,)).fetchone()
    if not (order is not None and ref is not None):
        raise RuntimeError("REFUND_ORDER_MISSING")

    norm_status = (wx_status or "PROCESSING").strip().upper()
    dedupe_key = f"refund:{ref['out_refund_no']}"
    slow_dedupe_key = f"refund_slow:{ref['out_refund_no']}"

    # Fix C02 & R03: Never regress finalized SUCCESS/MANUAL_COMPLETED or verified terminal CLOSED!
    # Both offline voucher and later WeChat disbursement are cash facts.
    # Keep them independently; never treat two routes as one payment.
    if (ref["status"]=="MANUAL_COMPLETED" and ref["closed_manual_authorized_at"] and norm_status=="SUCCESS"
        and not _validate_refund_attribution(source=source,norm_status=norm_status,order=order,ref=ref,cfg=cfg,
          wx_mchid=wx_mchid,wx_refund_id=wx_refund_id,wx_out_refund_no=wx_out_refund_no,wx_tx_id=wx_tx_id,
          wx_out_trade_no=wx_out_trade_no,wx_currency=wx_currency,wx_total_fen=wx_total_fen,wx_refund_fen=wx_refund_fen)):
        newly=conn.execute("""UPDATE refunds SET overlapping_wx_refund_fen=%s,overlapping_wx_seen_at=%s
              WHERE id=%s AND overlapping_wx_refund_fen IS NULL RETURNING id""",(wx_refund_fen,now,ref["id"])).fetchone()
        # Only the provider knows when its second money transfer happened.
        # Identical later receipts may fill missing fields, never rewrite facts.
        conn.execute("""UPDATE refunds SET overlapping_wx_event_at=COALESCE(overlapping_wx_event_at,%s),
           overlapping_wx_customer_fen=COALESCE(overlapping_wx_customer_fen,%s)
           WHERE id=%s AND overlapping_wx_refund_fen=%s""",
           (channel_event_at,channel_customer_refund_fen if type(channel_customer_refund_fen) is int
               and 0<=channel_customer_refund_fen<=wx_refund_fen else None,ref["id"],wx_refund_fen))
        if newly:
            conn.execute("UPDATE orders SET anomaly_reason='REFUND_FACT_OVERCOMMITTED_MANUAL_REVIEW',updated_at=%s WHERE id=%s",(now,order["id"]))
            # No further payout on conflicting cash evidence. Preserve a remitted
            # commission (or an in-flight original that still needs to be queried).
            blocked=conn.execute("""UPDATE profit_sharing_intents SET status='PAUSED',
                last_error='REFUND_FACT_OVERCOMMITTED_MANUAL_REVIEW',updated_at=%s
                WHERE order_id=%s AND NOT request_dispatched AND receiver_success_at IS NULL
                AND status IN ('PENDING','PAUSED') RETURNING id""",(now,order["id"])).fetchone()
            if blocked:
                pause_job_by_dedupe_key(conn,dedupe_key=f"split:{order['out_trade_no']}",
                     reason='REFUND_FACT_OVERCOMMITTED_MANUAL_REVIEW',now=now)
            conn.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,reason,created_at)
              VALUES('SYSTEM',%s,'OVERLAPPING_CHANNEL_REFUND','ORDER',%s,'REFUND_FACT_OVERCOMMITTED_MANUAL_REVIEW',%s)""",(source,order["out_trade_no"],now))
        if job: complete_job_in_tx(conn,job,now=now)
        return {"outcome":"OVERLAPPING_CHANNEL_REFUND","idempotent":not newly}
    if ref["status"] in ("SUCCESS", "MANUAL_COMPLETED"):
        if (ref["status"] == "SUCCESS" and norm_status == "SUCCESS"
                and ref["channel"] == "WECHAT_API" and wx_refund_id == ref["wx_refund_id"]
                and wx_refund_fen == ref["actual_refund_fen"] and not _validate_refund_attribution(
                    source=source, norm_status=norm_status, order=order, ref=ref, cfg=cfg,
                    wx_mchid=wx_mchid, wx_refund_id=wx_refund_id, wx_out_refund_no=wx_out_refund_no,
                    wx_tx_id=wx_tx_id, wx_out_trade_no=wx_out_trade_no, wx_currency=wx_currency,
                    wx_total_fen=wx_total_fen, wx_refund_fen=wx_refund_fen,
                )):
            conn.execute("""
                UPDATE refunds SET channel_event_at=COALESCE(channel_event_at,%s),
                    channel_customer_refund_fen=COALESCE(channel_customer_refund_fen,%s)
                WHERE id=%s
                """, (channel_event_at, channel_customer_refund_fen if
                      type(channel_customer_refund_fen) is int and
                      0 <= channel_customer_refund_fen <= wx_refund_fen else None, ref["id"]))
        if job is not None:
            complete_job_in_tx(conn, job, now=now)
        return {"outcome": ref["status"], "out_refund_no": ref["out_refund_no"], "idempotent": True}

    if ref["status"] == "CLOSED" and norm_status not in ("SUCCESS", "CLOSED"):
        if job is not None:
            complete_job_in_tx(conn, job, now=now)
        return {"outcome": "CLOSED", "out_refund_no": ref["out_refund_no"], "idempotent": True}

    if (
        (ref["status"] == "SHORT_REFUND_REVIEW" and norm_status != "SUCCESS")
        or (ref["status"] == "ABNORMAL" and norm_status not in ("SUCCESS", "CLOSED"))
    ):
        if job is not None:
            complete_job_in_tx(conn, job, now=now)
        return {"outcome": ref["status"], "out_refund_no": ref["out_refund_no"], "idempotent": True}

    if ref["channel"] != "WECHAT_API":
        if job is not None:
            complete_job_in_tx(conn, job, now=now)
        return {"outcome": "MANUAL_CHANNEL_REQUIRED", "out_refund_no": ref["out_refund_no"]}

    # Pending facts are also checked, so an unverified provider id cannot poison
    # later terminal attribution. Terminal rows above remain monotonic.
    mismatches = _validate_refund_attribution(
        source=source, norm_status=norm_status, order=order, ref=ref, cfg=cfg,
        wx_mchid=wx_mchid, wx_refund_id=wx_refund_id, wx_out_refund_no=wx_out_refund_no,
        wx_tx_id=wx_tx_id, wx_out_trade_no=wx_out_trade_no, wx_currency=wx_currency,
        wx_total_fen=wx_total_fen, wx_refund_fen=wx_refund_fen,
    )
    if mismatches:
        if ref["status"] == "CLOSED" and norm_status == "CLOSED":
            if job is not None:
                complete_job_in_tx(conn, job, now=now)
            return {"outcome": "CLOSED", "out_refund_no": ref["out_refund_no"], "idempotent": True}
        reason = ";".join(mismatches)
        if job is not None:
            ok, _ = _reschedule_refund_job_in_tx(
                conn, job, ref, reason=reason, now=now,
                delay_seconds=30 if job.job_type == "REFUND_EXECUTE" else 21600,
            )
            if not ok:
                return {"outcome": "STALE_LEASE", "reason": reason}
        else:
            enqueue_job(
                conn, job_type="REFUND_EXECUTE", dedupe_key=dedupe_key,
                payload={"refund_id": int(ref["id"]), "out_refund_no": ref["out_refund_no"]},
                run_after=now, now=now, reset_if_cancelled=True,
                allow_reopen_failed=True, extend_attempts_on_resume=5,
            )
        # A bad SUCCESS cannot erase a previously verified CLOSED and reclaim
        # its released reservation. It remains CLOSED and raises an alert instead.
        if ref["status"] != "CLOSED":
            conn.execute(
                "UPDATE refunds SET status = 'UNKNOWN_PENDING_QUERY', last_error = %s, updated_at = %s WHERE id = %s",
                (safe_financial_reason(reason), now, ref["id"]),
            )
        conn.execute(
            """
            INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
            VALUES ('SYSTEM', %s, 'REFUND_FACT_MISMATCH_KEEP_POLLING', 'REFUND', %s, %s, %s)
            """,
            (source, ref["out_refund_no"], safe_financial_reason(reason), now),
        )
        return {"outcome": "MISMATCH", "reason": reason}

    if norm_status == "SUCCESS":
        if not (wx_refund_fen is not None):
            raise RuntimeError("REFUND_AMOUNT_MISSING")
        actual_int = int(wx_refund_fen)
        req_int = int(ref["requested_fen"])

        # Fix C03: Short refund MUST NOT mark SUCCESS or COMPLETED!
        if actual_int < req_int:
            if job is not None:
                fail_job_in_tx(conn, job, last_error=f"SHORT_REFUND:{actual_int}<{req_int}", now=now)
            diff = req_int - actual_int
            conn.execute(
                """
                UPDATE refunds
                SET rejection_recovery_authorized = FALSE, status = 'SHORT_REFUND_REVIEW',
                    external_dispatched = TRUE,
                    attribution_verified_at = %s,
                    wx_refund_id = %s,
                    actual_refund_fen = %s,
                    short_refund_diff_fen = %s,
                    channel_event_at = COALESCE(channel_event_at, %s),
                    channel_customer_refund_fen = COALESCE(channel_customer_refund_fen, %s),
                    last_error = %s,
                    updated_at = %s
                WHERE id = %s
                """,
                (now, wx_refund_id, actual_int, diff, channel_event_at,
                 channel_customer_refund_fen if type(channel_customer_refund_fen) is int
                 and 0 <= channel_customer_refund_fen <= actual_int else None,
                 f"SHORT_REFUND:{actual_int}<{req_int}", now, ref["id"]),
            )
            if ref["appeal_id"]:
                conn.execute(
                    "UPDATE after_sales_appeals SET status = 'UNDER_REVIEW', updated_at = %s WHERE id = %s",
                    (now, ref["appeal_id"]),
                )
            conn.execute(
                """
                INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
                VALUES ('SYSTEM', %s, 'SHORT_REFUND_ALERT', 'REFUND', %s, %s, %s)
                """,
                (source, ref["out_refund_no"], f"actual={actual_int} requested={req_int} diff={diff}", now),
            )
            return {"outcome": "SHORT_REFUND_REVIEW", "actual_refund_fen": actual_int, "diff_fen": diff}

        # Verified exact full SUCCESS -> record unconditionally & close both fast & slow refund jobs!
        if job is not None:
            complete_job_in_tx(conn, job, now=now)
        conn.execute(
            "UPDATE background_jobs SET status = 'SUCCEEDED', needs_escalation = FALSE, lease_until = NULL, last_error = '', updated_at = %s WHERE dedupe_key = ANY(%s)",
            (now, [dedupe_key, slow_dedupe_key]),
        )

        conn.execute(
            """
            UPDATE refunds
            SET rejection_recovery_authorized = FALSE, status = 'SUCCESS',
                external_dispatched = TRUE,
                attribution_verified_at = %s,
                company_absorbed_commission_fen = 0,
                wx_refund_id = %s,
                actual_refund_fen = %s,
                short_refund_diff_fen = 0,
                succeeded_at = COALESCE(succeeded_at, %s),
                channel_event_at = COALESCE(channel_event_at, %s),
                channel_customer_refund_fen = COALESCE(channel_customer_refund_fen, %s),
                last_error = '',
                updated_at = %s
            WHERE id = %s
            """,
            (now, wx_refund_id, actual_int, now, channel_event_at,
             channel_customer_refund_fen if type(channel_customer_refund_fen) is int
             and 0 <= channel_customer_refund_fen <= actual_int else None, now, ref["id"]),
        )
        _record_order_absorbed_commission_if_split_succeeded(conn, order, int(ref["id"]), now)

        total_refunded = int(
            conn.execute(
                "SELECT COALESCE(SUM(actual_refund_fen), 0) AS s FROM refunds WHERE order_id = %s AND status IN ('SUCCESS', 'MANUAL_COMPLETED')",
                (order["id"],),
            ).fetchone()["s"]
        )
        committed = _compute_committed_refund_fen(conn, int(order["id"]))
        if committed > int(order["amount_fen"]):
            # A contradictory late SUCCESS after a verified CLOSED is a real
            # cash fact, not a normal resurrection. Record it and freeze further
            # financial action for reconciliation rather than hiding the payout.
            conn.execute(
                "UPDATE orders SET pay_status = 'ANOMALY_REVIEW', anomaly_reason = 'REFUND_FACT_OVERCOMMITTED_MANUAL_REVIEW', updated_at = %s WHERE id = %s",
                (now, order["id"]),
            )
            conn.execute(
                """
                INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
                VALUES ('SYSTEM', %s, 'REFUND_TERMINAL_CONFLICT_ALERT', 'REFUND', %s, %s, %s)
                """,
                (source, ref["out_refund_no"], f"committed={committed},total={order['amount_fen']}", now),
            )
        elif total_refunded >= int(order["amount_fen"]):
            finish_full_refund(conn, order, now)
        if ref["appeal_id"]:
            conn.execute(
                "UPDATE after_sales_appeals SET status = 'COMPLETED', updated_at = %s WHERE id = %s",
                (now, ref["appeal_id"]),
            )
        authoritative = conn.execute("SELECT * FROM orders WHERE id=%s",(order["id"],)).fetchone()
        if authoritative["pay_status"] != "ANOMALY_REVIEW":
            _resume_split_after_hold_cleared(conn, authoritative, cfg, now)
        return {"outcome": "SUCCESS", "out_refund_no": ref["out_refund_no"], "actual_refund_fen": actual_int}

    if norm_status == "CLOSED":
        if job is not None:
            complete_job_in_tx(conn, job, now=now)
        conn.execute(
            "UPDATE refunds SET rejection_recovery_authorized = FALSE, status = 'CLOSED', external_dispatched = TRUE, attribution_verified_at = %s, wx_refund_id = %s, last_error = %s, updated_at = %s WHERE id = %s",
            (now, wx_refund_id, ("WX_REFUND_CLOSED" if wx_status == "CLOSED" else "WX_REFUND_ABNORMAL"), now, ref["id"]),
        )
        conn.execute(
            "UPDATE background_jobs SET status = 'SUCCEEDED', needs_escalation = FALSE, lease_until = NULL, updated_at = %s WHERE dedupe_key = ANY(%s)",
            (now, [dedupe_key, slow_dedupe_key]),
        )
        if ref["appeal_id"]:
            # The attempt ended, not the approved refund obligation. Keep
            # the appeal (and therefore the split) on hold for verified follow-up.
            conn.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,reason,created_at)
                SELECT 'SYSTEM',%s,'REFUND_CLOSED_NEEDS_FOLLOWUP','REFUND',%s,'WX_REFUND_CLOSED',%s
                WHERE NOT EXISTS (SELECT 1 FROM audit_events WHERE event_type='REFUND_CLOSED_NEEDS_FOLLOWUP'
                                  AND resource_type='REFUND' AND resource_id=%s)""",
                (source,ref["out_refund_no"],now,ref["out_refund_no"]))
        return {"outcome": "CLOSED", "out_refund_no": ref["out_refund_no"]}

    if norm_status == "ABNORMAL":
        if job is not None:
            fail_job_in_tx(conn, job, last_error="WX_REFUND_ABNORMAL", now=now)
        conn.execute(
            "UPDATE refunds SET rejection_recovery_authorized = FALSE, status = 'ABNORMAL', external_dispatched = TRUE, attribution_verified_at = %s, wx_refund_id = %s, last_error = %s, updated_at = %s WHERE id = %s",
            (now, wx_refund_id, ("WX_REFUND_CLOSED" if wx_status == "CLOSED" else "WX_REFUND_ABNORMAL"), now, ref["id"]),
        )
        conn.execute(
            """
            INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
            VALUES ('SYSTEM', %s, 'REFUND_ABNORMAL_MANUAL_ALERT', 'REFUND', %s, 'Provider intervention required; reservation retained', %s)
            """,
            (source, ref["out_refund_no"], now),
        )
        return {"outcome": "ABNORMAL", "out_refund_no": ref["out_refund_no"]}

    # PROCESSING
    if job is not None:
        delay_sec = 21600 if job.job_type == "REFUND_RECONCILE_SLOW" else 10
        ok, exhausted = _reschedule_refund_job_in_tx(
            conn, job, ref, reason="REFUND_PROCESSING_POLL", now=now, delay_seconds=delay_sec,
        )
        if not ok:
            return {"outcome": "STALE_LEASE"}
        next_st = "UNKNOWN_PENDING_QUERY" if exhausted else "PROCESSING"
    else:
        next_st = "PROCESSING"

    conn.execute(
        "UPDATE refunds SET rejection_recovery_authorized = FALSE, status = %s, external_dispatched = TRUE, attribution_verified_at = %s, wx_refund_id = %s, updated_at = %s WHERE id = %s AND status NOT IN ('SUCCESS', 'MANUAL_COMPLETED', 'CLOSED')",
        (next_st, now, wx_refund_id, now, ref["id"]),
    )
    return {"outcome": next_st, "out_refund_no": ref["out_refund_no"]}


def _approve_original_delivery(pg, cfg, clock, appeal_no, reviewer, note):
    if not note.strip() or len(note) > 1000:
        raise HTTPException(400, "请记录核实依据（1–1000 字）")
    with pg.transaction("api") as conn:
        meta = conn.execute(
            """SELECT a.id,a.order_id,o.buyer_user_id FROM after_sales_appeals a
            JOIN orders o ON o.id=a.order_id WHERE a.appeal_no=%s""",
            (appeal_no,),
        ).fetchone()
        if not meta:
            raise HTTPException(404, "原单申诉不存在")
        conn.execute(
            "SELECT id FROM users WHERE id=%s FOR NO KEY UPDATE",
            (meta["buyer_user_id"],),
        ).fetchone()
        o = conn.execute(
            "SELECT * FROM orders WHERE id=%s FOR UPDATE", (meta["order_id"],)
        ).fetchone()
        a = conn.execute(
            "SELECT * FROM after_sales_appeals WHERE id=%s FOR UPDATE", (meta["id"],)
        ).fetchone()
        if (
            o["payment_appid"] != cfg.wx_appid
            or o["payment_mchid"] != cfg.wxpay_mchid
            or a["appellant_user_id"] != o["buyer_user_id"]
            or a["reason_code"] != "REQUEST_LATE_FULFILLMENT"
        ):
            raise HTTPException(409, "须有本商户原付款人明确申请补发")
        if (
            a["status"] == "COMPLETED"
            and conn.execute(
                """SELECT 1 FROM audit_events WHERE
              event_type='LATE_ORIGINAL_FULFILLED' AND resource_type='APPEAL' AND resource_id=%s""",
                (appeal_no,),
            ).fetchone()
        ):
            return {"appeal": _serialize_appeal(a), "refund": None, "idempotent": True}
        now = clock.now_utc()
        if (
            a["status"] not in ("SUBMITTED", "UNDER_REVIEW")
            or o["pay_status"] != "ANOMALY_REVIEW"
            or o["anomaly_reason"] != "PAYMENT_AFTER_LOCAL_CLOSE"
            or not o["channel_payment_verified"]
            or not o["paid_at"]
            or not o["transaction_id"]
            or o["write_deadline_at"] is not None
            or not o["paid_at"] <= now < order_deadline(o, o["paid_at"])
            or o["profit_sharing_enabled"]
            or o["promo_entitlement_id"] is not None
            or o["commission_fen"]
        ):
            raise HTTPException(
                409, "原单尚未核清、原期限无效或涉及推广，不可补发；请走售后核实"
            )
        # There is no replacement-order relationship. Fail closed when
        # this buyer has *any* other order, even with different options. New
        # checkout serializes on the same buyer lock before inserting an order.
        ambiguous = conn.execute(
            """SELECT
              EXISTS(SELECT 1 FROM orders WHERE buyer_user_id=%s AND id<>%s)
              OR EXISTS(SELECT 1 FROM experiences WHERE order_id=%s)
              OR EXISTS(SELECT 1 FROM refunds WHERE order_id=%s)
              OR EXISTS(SELECT 1 FROM profit_sharing_intents WHERE order_id=%s)
              OR EXISTS(SELECT 1 FROM after_sales_appeals WHERE order_id=%s AND id<>%s)
              AS blocked""",
            (o["buyer_user_id"], o["id"], o["id"], o["id"], o["id"], o["id"], a["id"]),
        ).fetchone()
        if ambiguous["blocked"]:
            raise HTTPException(
                409, "存在其他交易、交付或售后记录，不可补发；先核清款项"
            )
        _fulfill_verified_order(
            conn, cfg, o, now, o["paid_at"], o["transaction_id"], o["payer_total_fen"]
        )
        updated = conn.execute(
            """UPDATE after_sales_appeals SET status='COMPLETED',reviewer_id=%s,
            resolution_note=%s,reviewed_at=%s,updated_at=%s WHERE id=%s RETURNING *""",
            (reviewer, note.strip(), now, now, a["id"]),
        ).fetchone()
        conn.execute(
            """INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,reason,created_at)
            VALUES('ADMIN',%s,'LATE_ORIGINAL_FULFILLED','APPEAL',%s,'Buyer requested original delivery; original payment deadline retained',%s)""",
            (reviewer, appeal_no, now),
        )
        return {
            "appeal": _serialize_appeal(updated),
            "refund": None,
            "idempotent": False,
        }


def _require_original_paid_order(order, cfg, pay_gw=None):
    if not order["channel_payment_verified"] or order["paid_at"] is None or order.get("historical_payment_clock_review"):
        raise HTTPException(409,"尚未确认原单实付，请先核对订单，不可执行退款")
    if order["anomaly_reason"] == "REFUND_FACT_OVERCOMMITTED_MANUAL_REVIEW":
        raise HTTPException(409,"该单资金凭证冲突，不可继续退款")
    remit = (order["payment_appid"],order["payment_mchid"])
    if remit != (cfg.wx_appid,cfg.wxpay_mchid) or (not cfg.mock_mode and not all(remit)):
        raise HTTPException(409,"原付款商户未匹配，不可执行退款")
    if pay_gw is not None:
        live = pay_gw.settings
        if remit != (live.wx_appid,live.wxpay_mchid) or live.mock_mode != cfg.mock_mode:
            raise HTTPException(409,"原付款商户未匹配，不可执行退款")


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
                 refund_bases=REFUND_BASES,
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


def validate_refund_review(terms, appeal_no, snapshot, amount):
    """Check both operator entry points against the locked original order."""
    if terms["blocked"]:
        raise HTTPException(409, terms["blocked"])
    if (terms["appeal"] or {}).get("appeal_no", "") != appeal_no:
        raise HTTPException(409, "售后申请已变化，请刷新原单后核对")
    if snapshot != (terms["split_state"], terms["remaining_fen"]):
        raise HTTPException(409, "可退金额或分账状态已变化，请刷新原单后核对")
    if terms["remainder_only"] and amount != terms["remaining_fen"]:
        raise HTTPException(409, "分佣额度不足，只能退清本单剩余金额")


def _validate_refund_approval(basis: str, reason: str, amount: int | None) -> None:
    # The buyer's own reason and any public reply are never evidence of approval.
    if not isinstance(basis, str) or basis not in REFUND_BASES:
        raise HTTPException(422, "请选择核实后的退款事由")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 300 or "\x00" in reason:
        raise HTTPException(422, "请填写核实依据和退款范围，最多 300 字")
    if type(amount) is not int or amount <= 0:
        raise HTTPException(422, "请明确填写大于零的退款金额")


def check_refund_replay(conn, order_no, refund, amount, basis, reason, public_note, original_note):
    approval = conn.execute(
        """SELECT reason,metadata_json->>'basis' AS basis FROM audit_events
           WHERE event_type='REFUND_SCOPE_RECORDED' AND resource_type='ORDER'
             AND resource_id=%s AND metadata_json->>'refund'=%s ORDER BY id DESC LIMIT 1""",
        (order_no, refund["out_refund_no"]),
    ).fetchone()
    # A pre-policy receipt can still be read without creating a new scope record.
    if approval is None:
        if amount is not None and amount != refund["requested_fen"]:
            raise HTTPException(409, "原退款已受理，金额已变化，请查看原单")
        return
    if (amount != refund["requested_fen"] or basis != approval["basis"]
            or reason.strip() != approval["reason"] or public_note != original_note):
        raise HTTPException(409, "原退款已受理，金额、事由或说明已变化，请查看原单")


def review_appeal_and_decide(
    pg: PgDatabase,
    pay_gw: WeChatPayGateway,
    cfg: HopeSettings,
    clock: Clock,
    *,
    appeal_no: str,
    reviewer_id: str,
    decision: str,  # APPROVE_REFUND | REJECT
    approved_refund_fen: int | None = None,
    refund_basis: str = "",
    reason: str = "",
    review_snapshot: tuple[str | None, int | None] | None = None,
    resolution_note: str = "",
    existing_conn: Any = None,
) -> dict[str, Any]:
    """
    Fixes C04, R02, R03, I07:
    - PENDING split is paused safely BEFORE Phase-B commit-gate can run!
    - Dispatched / PROCESSING split MUST be queried externally; results apply via shared
      `apply_profit_share_fact_in_tx`!
    - Fix R02: 404 RESOURCE_NOT_EXISTS on a dispatched split NEVER clears `request_dispatched`
      or allows assuming unsplit — blocks with 409 because an in-flight request may still settle!
      Only verified terminal WeChat SUCCESS or receiver CLOSED unblocks refund approval!
    """
    now = clock.now_utc()

    if decision == "FULFILL_ORIGINAL":
        return _approve_original_delivery(pg,cfg,clock,appeal_no,reviewer_id,resolution_note)

    need_query_snap: dict[str, Any] | None = None
    with (nullcontext(existing_conn) if existing_conn is not None else pg.transaction("api")) as conn:
        ap_meta = conn.execute("SELECT id, order_id FROM after_sales_appeals WHERE appeal_no = %s", (appeal_no,)).fetchone()
        if ap_meta is None:
            raise HTTPException(404, "申诉单不存在")
        order_id_ref = int(ap_meta["order_id"])

        order = conn.execute("SELECT * FROM orders WHERE id = %s FOR UPDATE", (order_id_ref,)).fetchone()
        intent = conn.execute(
            "SELECT * FROM profit_sharing_intents WHERE order_id = %s FOR UPDATE",
            (order_id_ref,),
        ).fetchone()
        ap = conn.execute("SELECT * FROM after_sales_appeals WHERE id = %s FOR UPDATE", (ap_meta["id"],)).fetchone()
        if not (order is not None and ap is not None):
            raise RuntimeError("APPEAL_ORDER_MISSING")

        if decision == "APPROVE_REFUND":
            existing = conn.execute("SELECT * FROM refunds WHERE appeal_id=%s",(ap["id"],)).fetchone()
            if existing:
                check_refund_replay(conn, order["out_trade_no"], existing, approved_refund_fen,
                                    refund_basis, reason, resolution_note, ap["resolution_note"])
                return {"appeal":_serialize_appeal(ap),"refund":_serialize_refund(existing),"idempotent":True}
            _validate_refund_approval(refund_basis, reason, approved_refund_fen)
            _require_original_paid_order(order,cfg,pay_gw)
        if intent and intent["status"] == "PENDING" and not intent["request_dispatched"] and decision == "APPROVE_REFUND":
            conn.execute(
                "UPDATE profit_sharing_intents SET status = 'PAUSED', last_error = %s, updated_at = %s WHERE id = %s",
                (f"REVIEW_FREEZE:{appeal_no}", now, intent["id"]),
            )
            pause_job_by_dedupe_key(
                conn, dedupe_key=f"split:{order['out_trade_no']}", reason=f"REVIEW_FREEZE:{appeal_no}", now=now
            )
        elif (
            decision == "APPROVE_REFUND"
            and intent
            and intent["status"] not in ("SUCCESS", "CANCELLED", "UNFROZEN")
            and (intent["status"] == "PROCESSING" or intent["request_dispatched"])
        ):
            need_query_snap = {
                "intent_id": int(intent["id"]),
                "order_id": order_id_ref,
                "out_trade_no": str(order["out_trade_no"]),
                "transaction_id": str(intent["transaction_id"]),
                "out_order_no": str(intent["out_order_no"]),
                "receiver_openid": str(intent["receiver_openid"]),
            }

    if need_query_snap is not None:
        if existing_conn is not None:
            # Never contact a provider while the operator's original-order lock is held.
            raise HTTPException(409, "原分账仍在核实，请先查清结果再退款")
        try:
            q_res = pay_gw.query_profitsharing(
                transaction_id=need_query_snap["transaction_id"],
                out_order_no=need_query_snap["out_order_no"],
            )
        except WeChatPayError as exc:
            raise HTTPException(409, f"已发起的分账单状态未知（查询异常），禁止按未分账核准退款：{exc}") from exc
        if q_res.http_status == 404 and str(q_res.data.get("code", "")).upper() == "RESOURCE_NOT_EXISTS":
            # Fix R02: 404 ONLY proves the split order was not observed at query time — NEVER proves
            # an in-flight worker won't send right after! NEVER clear request_dispatched on 404!
            raise HTTPException(
                409,
                "分账已进入外发阶段，查询返回 404 不能排除在途请求随后出款；请等待分账执行结束并核清明确终态（SUCCESS/CLOSED）后再核准退款",
            )
        if q_res.http_status not in (200, 201):
            raise HTTPException(409, f"已发起的分账单状态未知（HTTP {q_res.http_status}），请核清分账终态后再核准退款")

        outcome, detail_id, wx_order_id, channel_reason = _verify_receiver_success(
            q_res.data,
            expected_tx_id=need_query_snap["transaction_id"],
            expected_out_order_no=need_query_snap["out_order_no"],
            expected_openid=need_query_snap["receiver_openid"],
            expected_amount=FIXED_COMMISSION_FEN,
        )
        now_q = clock.now_utc()
        if outcome in ("SUCCESS", "FAILED"):
            with pg.transaction("api") as conn:
                apply_profit_share_fact_in_tx(
                    conn,
                    order_id=need_query_snap["order_id"],
                    source="APPEAL_REVIEW",
                    outcome=outcome,
                    wx_order_id=wx_order_id,
                    detail_id=detail_id,
                    reason=channel_reason,
                    now=now_q,
                    channel_details=q_res.data,
                    channel_event_at=_receiver_event_time(q_res.data, detail_id, need_query_snap["receiver_openid"]) if outcome == "SUCCESS" else None,
                )
        else:
            raise HTTPException(409, f"该订单分账仍在途或结果未核清（{outcome}: {channel_reason}），禁止按未出款核准退款")

    now2 = clock.now_utc()
    with (nullcontext(existing_conn) if existing_conn is not None else pg.transaction("api")) as conn:
        order = conn.execute("SELECT * FROM orders WHERE id = %s FOR UPDATE", (order_id_ref,)).fetchone()
        intent = conn.execute(
            "SELECT * FROM profit_sharing_intents WHERE order_id = %s FOR UPDATE",
            (order_id_ref,),
        ).fetchone()
        ap = conn.execute("SELECT * FROM after_sales_appeals WHERE appeal_no = %s FOR UPDATE", (appeal_no,)).fetchone()
        if not (order is not None and ap is not None):
            raise RuntimeError("APPEAL_ORDER_MISSING")

        existing_ref = conn.execute("SELECT * FROM refunds WHERE appeal_id = %s", (ap["id"],)).fetchone()
        if existing_ref is not None:
            if decision == "APPROVE_REFUND":
                check_refund_replay(conn, order["out_trade_no"], existing_ref, approved_refund_fen,
                                    refund_basis, reason, resolution_note, ap["resolution_note"])
                return {"appeal": _serialize_appeal(ap), "refund": _serialize_refund(existing_ref), "idempotent": True}
            raise HTTPException(409, "该申诉已生成退款单，不可改为驳回")
        if ap["status"] not in ("SUBMITTED", "UNDER_REVIEW"):
            raise HTTPException(409, f"该申诉已处理完成（当前状态：{ap['status']}），不可重复审核")

        if decision == "REJECT":
            conn.execute(
                """
                UPDATE after_sales_appeals
                SET status = 'REJECTED', reviewer_id = %s, resolution_note = %s, reviewed_at = %s, updated_at = %s
                WHERE id = %s
                """,
                (reviewer_id, resolution_note[:1000], now2, now2, ap["id"]),
            )
            _resume_split_after_hold_cleared(conn, order, cfg, now2)
            updated_ap = conn.execute("SELECT * FROM after_sales_appeals WHERE id = %s", (ap["id"],)).fetchone()
            return {"appeal": _serialize_appeal(updated_ap), "refund": None, "idempotent": False}

        if decision != "APPROVE_REFUND":
            raise HTTPException(400, "decision 仅支持 APPROVE_REFUND 或 REJECT")

        _require_original_paid_order(order,cfg,pay_gw)
        if _unfreeze_pending(intent):
            raise HTTPException(409, "剩余资金解冻已进入渠道核查，结果未确认前不可核准退款")

        # Re-check intent AFTER re-acquiring order lock (C04 & R02)
        if intent and intent["status"] not in ("SUCCESS", "CANCELLED", "UNFROZEN") and (
            intent["status"] == "PROCESSING" or intent["request_dispatched"]
        ):
            raise HTTPException(409, "分账处于在途或已外发未知状态，请先核清分账终态后再核准退款")

        if review_snapshot is not None:
            terms = refund_terms(conn, order, intent, cfg, pay_gw)
            validate_refund_review(terms, appeal_no, review_snapshot, approved_refund_fen)
            committed_refund_fen = terms["reserved_fen"]
        else:
            committed_refund_fen = _compute_committed_refund_fen(conn, int(order["id"]))
        max_refundable_fen = int(order["amount_fen"]) - committed_refund_fen
        refund_fen = approved_refund_fen
        if refund_fen <= 0 or refund_fen > max_refundable_fen:
            raise HTTPException(
                400,
                f"核准退款金额无效：本次申请 {refund_fen} 分，超过当前剩余可退额度 {max_refundable_fen} 分（订单总额 {order['amount_fen']} 分，已退/在途/待核 {committed_refund_fen} 分）",
            )

        split_succeeded = bool(intent and intent["status"] == "SUCCESS")
        if intent and intent["status"] in ("PENDING", "PAUSED") and not intent["request_dispatched"]:
            # Approval reserves refund capacity; it is not a channel money fact.
            # Even a proposed full refund must not cancel an unsent commission.
            conn.execute(
                "UPDATE profit_sharing_intents SET status = 'PAUSED', last_error = 'REFUND_PENDING', updated_at = %s WHERE id = %s",
                (now2, intent["id"]),
            )
            pause_job_by_dedupe_key(
                conn, dedupe_key=f"split:{order['out_trade_no']}", reason="REFUND_PENDING", now=now2,
            )

        paid_ref = order["paid_at"] or order["created_at"]
        exceeds_365 = bool(ap["exceeds_365_days"] or (now2 - paid_ref) > timedelta(days=365))
        out_refund_no = f"RF_{order['out_trade_no']}_A{ap['id']}"
        appeal_status = "MANUAL_CHANNEL_REQUIRED" if exceeds_365 else "APPROVED_REFUND"
        refund_channel = "MANUAL_OFFLINE" if exceeds_365 else "WECHAT_API"

        conn.execute(
            """
            UPDATE after_sales_appeals
            SET status = %s, reviewer_id = %s, resolution_note = %s,
                approved_refund_fen = %s, exceeds_365_days = %s,
                reviewed_at = %s, updated_at = %s
            WHERE id = %s
            """,
            (appeal_status, reviewer_id, resolution_note[:1000], refund_fen, exceeds_365, now2, now2, ap["id"]),
        )

        preview_absorbed = FIXED_COMMISSION_FEN if (split_succeeded and int(order.get("absorbed_commission_fen") or 0) == 0) else 0
        ref_row = conn.execute(
            """
            INSERT INTO refunds (
                out_refund_no, order_id, appeal_id, channel, requested_fen,
                split_already_succeeded, company_absorbed_commission_fen,
                status, requested_at, created_at, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'PENDING', %s, %s, %s)
            RETURNING *
            """,
            (
                out_refund_no,
                order["id"],
                ap["id"],
                refund_channel,
                refund_fen,
                split_succeeded,
                0,
                now2,
                now2,
                now2,
            ),
        ).fetchone()
        if not (ref_row is not None):
            raise RuntimeError("REFUND_INSERT_NO_RESULT")

        scope = "TERMINATE_UNUSED" if refund_fen == max_refundable_fen else "AMOUNT_ONLY"
        conn.execute(
            """INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,reason,metadata_json,created_at)
               VALUES('ADMIN',%s,'REFUND_SCOPE_RECORDED','ORDER',%s,%s,%s::jsonb,%s)""",
            (reviewer_id, order["out_trade_no"], reason.strip(), json.dumps({
                "refund": out_refund_no, "appeal": appeal_no, "basis": refund_basis,
                "amount_fen": refund_fen, "scope": scope,
            }), now2),
        )

        if refund_channel == "WECHAT_API":
            enqueue_job(
                conn,
                job_type="REFUND_EXECUTE",
                dedupe_key=f"refund:{out_refund_no}",
                payload={"refund_id": int(ref_row["id"]), "out_refund_no": out_refund_no},
                run_after=now2,
                now=now2,
                max_attempts=10,
            )

        updated_ap = conn.execute("SELECT * FROM after_sales_appeals WHERE id = %s", (ap["id"],)).fetchone()
        serialized_refund = _serialize_refund(ref_row)
        serialized_refund["estimated_company_absorbed_commission_fen"] = preview_absorbed
        return {"appeal": _serialize_appeal(updated_ap), "refund": serialized_refund, "idempotent": False}


def execute_refund_job(
    pg: PgDatabase,
    pay_gw: WeChatPayGateway,
    clock: Clock,
    job: ClaimedJob,
    *,
    cfg: HopeSettings | None = None,
) -> dict[str, Any]:
    refund_pk = int(job.payload["refund_id"])
    now = clock.now_utc()
    cfg = cfg or pg.settings

    def defer_for_unfreeze(conn: Any, refund: dict[str, Any]) -> dict[str, Any]:
        checked_at = clock.now_utc()
        error = "REFUND_WAITING_FOR_UNFREEZE"
        if refund["external_dispatched"] or refund["attribution_verified_at"] or refund["wx_refund_id"]:
            # Do not route a possibly-sent refund back to the never-sent
            # resume button. Preserve the original reservation, query only.
            if not complete_job_in_tx(conn,job,now=checked_at):
                return {"outcome":"STALE_LEASE"}
            conn.execute("""UPDATE refunds SET status='UNKNOWN_PENDING_QUERY',last_error=%s,
                              updated_at=%s WHERE id=%s""",(error,checked_at,refund_pk))
            _schedule_slow_refund_reconcile(conn,refund_id=refund_pk,
                out_refund_no=refund["out_refund_no"],now=checked_at)
            conn.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,reason,created_at)
                 VALUES('WORKER',%s,'REFUND_UNFREEZE_QUERY_ONLY','REFUND',%s,%s,%s)""",
                 (job.lease_owner,refund["out_refund_no"],error,checked_at))
            return {"outcome":"WAITING_FOR_UNFREEZE_QUERY_ONLY"}
        ok, exhausted = reschedule_job_in_tx(
            conn, job, run_after=checked_at + timedelta(seconds=_backoff_seconds(job.attempts)),
            last_error=error, now=checked_at,
        )
        if ok and exhausted:
            conn.execute(
                "UPDATE refunds SET last_error=%s,updated_at=%s WHERE id=%s", (error,checked_at,refund_pk))
            conn.execute(
                """INSERT INTO audit_events
                    (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
                    VALUES ('WORKER', %s, 'REFUND_UNFREEZE_MANUAL_REVIEW', 'REFUND', %s, %s, %s)""",
                (job.lease_owner, str(refund_pk), error, checked_at),
            )
        return {"outcome": "STALE_LEASE" if not ok else ("MANUAL_REVIEW" if exhausted else "WAITING_FOR_UNFREEZE")}

    with pg.transaction("worker") as conn:
        ref_meta = conn.execute("SELECT order_id FROM refunds WHERE id = %s", (refund_pk,)).fetchone()
        if ref_meta is None:
            complete_job_in_tx(conn, job, now=now)
            return {"outcome": "MISSING"}
        order = conn.execute("SELECT * FROM orders WHERE id = %s FOR UPDATE", (ref_meta["order_id"],)).fetchone()
        ref = conn.execute("SELECT * FROM refunds WHERE id = %s FOR UPDATE", (refund_pk,)).fetchone()
        if order is None or ref is None:
            fail_job_in_tx(conn,job,last_error="REFUND_ORIGINAL_UNVERIFIED",now=now)
            return {"outcome":"MANUAL_REVIEW"}
        bg = conn.execute("SELECT status, lease_version, lease_until, payload_json FROM background_jobs WHERE id = %s FOR UPDATE", (job.id,)).fetchone()
        if (bg is None or bg["status"] != "RUNNING" or int(bg["lease_version"]) != job.lease_version
                or bg["lease_until"] is None or bg["lease_until"] <= now):
            return {"outcome": "STALE_LEASE"}
        if ref["channel"] != "WECHAT_API":
            complete_job_in_tx(conn, job, now=now)
            return {"outcome": "MANUAL_CHANNEL_REQUIRED"}
        if ref["status"] in ("SUCCESS", "CLOSED", "SHORT_REFUND_REVIEW", "MANUAL_COMPLETED"):
            complete_job_in_tx(conn, job, now=now)
            return {"outcome": ref["status"]}
        try:
            _require_original_paid_order(order,cfg,pay_gw)
        except HTTPException:
            fail_job_in_tx(conn,job,last_error="REFUND_ORIGINAL_UNVERIFIED",now=now)
            conn.execute("UPDATE refunds SET last_error='REFUND_ORIGINAL_UNVERIFIED',updated_at=%s WHERE id=%s",(now,ref["id"]))
            return {"outcome":"MANUAL_REVIEW"}
        expired = now - order["paid_at"] > timedelta(days=365)
        if expired and ref["status"]=="PENDING" and not ref["external_dispatched"] and not ref["wx_refund_id"] and not ref["attribution_verified_at"]:
            if _refund_blocked_by_unfreeze(conn,int(order["id"])):
                return defer_for_unfreeze(conn,ref)
            # This exact refund was provably never sent. Keep its approval,
            # reservation and identifier; only change how operations settle it.
            conn.execute("UPDATE refunds SET channel='MANUAL_OFFLINE',last_error='',updated_at=%s WHERE id=%s",(now,ref["id"]))
            conn.execute("""UPDATE after_sales_appeals SET status='MANUAL_CHANNEL_REQUIRED',
                          exceeds_365_days=TRUE, updated_at=%s WHERE id=%s""",(now,ref["appeal_id"]))
            conn.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,reason,created_at)
                             VALUES('WORKER',%s,'UNSENT_REFUND_OFFLINE_HANDOFF','REFUND',%s,'CHANNEL_TIME_LIMIT',%s)""",
                         (job.lease_owner,ref["out_refund_no"],now))
            complete_job_in_tx(conn,job,now=now)
            return {"outcome":"MANUAL_CHANNEL_REQUIRED"}
        # Delayed reconciliation stays read-only. Initial execution retries only an
        # unacknowledged, identical request after an authoritative absence result.
        already_dispatched = bool(
            job.job_type == "REFUND_RECONCILE_SLOW"
            or ref["external_dispatched"] or bool(ref["wx_refund_id"] or ref["attribution_verified_at"])
            or ref["status"] in ("PROCESSING", "UNKNOWN_PENDING_QUERY")
        )
        historical_resume = bg["payload_json"].get("historical_resume") is True
        if historical_resume and not already_dispatched:
            intent = conn.execute("SELECT * FROM profit_sharing_intents WHERE order_id=%s", (order["id"],)).fetchone()
            try:
                _assert_original_refund_resumable(conn, order, intent, ref, now)
            except HTTPException:
                reason = "HISTORICAL_REFUND_RESUME_REVIEW"
                fail_job_in_tx(conn, job, last_error=reason, now=now)
                conn.execute("UPDATE refunds SET last_error=%s,updated_at=%s WHERE id=%s", (reason, now, ref["id"]))
                return {"outcome":"MANUAL_REVIEW"}
        snap = {
            "refund_pk": int(ref["id"]),
            "out_refund_no": str(ref["out_refund_no"]),
            "order_id": int(order["id"]),
            "out_trade_no": str(order["out_trade_no"]),
            "transaction_id": str(order["transaction_id"] or ""),
            "total_fen": int(order["amount_fen"]),
            "requested_fen": int(ref["requested_fen"]),
            "already_dispatched": already_dispatched,
            "expired": expired, "paid_at": order["paid_at"],
            "provider_acknowledged": bool(ref["wx_refund_id"] or ref["attribution_verified_at"]),
            "historical_resume": historical_resume,
            "original_identity": _refund_identity(order,ref),
            "recovery_authorized": ref["rejection_recovery_authorized"] and ref["rejected_request"]==_refund_identity(order,ref),
        }
        if not already_dispatched:
            if _refund_blocked_by_unfreeze(conn, int(order["id"])):
                return defer_for_unfreeze(conn,ref)
            conn.execute(
                "UPDATE refunds SET external_dispatched = TRUE, status = 'PROCESSING', updated_at = %s WHERE id = %s",
                (now, ref["id"]),
            )

    sent_this_attempt=False
    try:
        if snap["already_dispatched"]:
            res = pay_gw.query_refund(out_refund_no=snap["out_refund_no"])
        # A query crossing the legal window may only repeat reconciliation.
        if (snap["already_dispatched"] and res.http_status == 404 and not snap["expired"]
                and clock.now_utc()-snap["paid_at"] > timedelta(days=365)):
            result=_retry_refund_query(pg,job,refund_pk,"REFUND_WINDOW_EXPIRED_QUERY_ONLY",clock)
            if result["outcome"] in {"RETRY","UNKNOWN_PENDING_QUERY"}:
                result["outcome"]="REFUND_WINDOW_EXPIRED_QUERY_ONLY"
            return result
        # A definitive original rejection + reviewed immutable original parameters
        # are mandatory; a query returning 404 alone never authorizes a resend.
        if not snap["already_dispatched"] or (
            not snap["expired"] and res.http_status == 404 and res.data.get("code") == "RESOURCE_NOT_EXISTS"
            and snap["recovery_authorized"] and not snap["provider_acknowledged"]
            and job.job_type != "REFUND_RECONCILE_SLOW"
        ):
            if snap["already_dispatched"]:
                # The query could have overlapped a callback or lease handoff.
                # Use global order -> refund -> job order; never reopen a terminal.
                with pg.transaction("worker") as conn:
                    original = conn.execute("SELECT * FROM orders WHERE id=%s FOR UPDATE", (snap["order_id"],)).fetchone()
                    try:
                        _require_original_paid_order(original,cfg,pay_gw)
                    except HTTPException:
                        fail_job_in_tx(conn,job,last_error="REFUND_ORIGINAL_UNVERIFIED",now=clock.now_utc())
                        return {"outcome":"MANUAL_REVIEW"}
                    intent = conn.execute("SELECT * FROM profit_sharing_intents WHERE order_id=%s FOR UPDATE",(original["id"],)).fetchone()
                    fresh = conn.execute("SELECT * FROM refunds WHERE id=%s FOR UPDATE", (refund_pk,)).fetchone()
                    lease = conn.execute("SELECT * FROM background_jobs WHERE id=%s FOR UPDATE", (job.id,)).fetchone()
                    if (not lease or lease["status"] != "RUNNING" or int(lease["lease_version"]) != job.lease_version
                            or not lease["lease_until"] or lease["lease_until"] <= clock.now_utc()):
                        return {"outcome": "STALE_LEASE"}
                    if not fresh or fresh["status"] not in ("PROCESSING", "UNKNOWN_PENDING_QUERY") or fresh["wx_refund_id"] or fresh["attribution_verified_at"]:
                        if fresh and fresh["status"] in ("SUCCESS","CLOSED","MANUAL_COMPLETED","SHORT_REFUND_REVIEW"):
                            complete_job_in_tx(conn, job, now=clock.now_utc())
                        return {"outcome": "REFUND_CHANGED_DURING_QUERY"}
                    checked_at=clock.now_utc()
                    if checked_at - original["paid_at"] > timedelta(days=365):
                        # A query crossed the channel time limit. Keep the exact
                        # reservation and original number, and settle this lease
                        # into reconciliation without ever sending another refund.
                        reason="REFUND_WINDOW_EXPIRED_QUERY_ONLY"
                        ok, _ = _reschedule_refund_job_in_tx(conn,job,fresh,reason=reason,
                            now=checked_at,delay_seconds=_backoff_seconds(job.attempts))
                        if not ok:
                            return {"outcome":"STALE_LEASE"}
                        conn.execute("""UPDATE refunds SET status='UNKNOWN_PENDING_QUERY',last_error=%s,
                                          updated_at=%s WHERE id=%s""",(reason,checked_at,refund_pk))
                        return {"outcome":reason}
                    if _refund_blocked_by_unfreeze(conn, snap["order_id"]):
                        return defer_for_unfreeze(conn,fresh)
                    if (not fresh["rejection_recovery_authorized"] or fresh["rejected_request"] != snap["original_identity"]
                            or _refund_identity(original,fresh)!=snap["original_identity"]):
                        _reschedule_refund_job_in_tx(conn,job,fresh,reason="HISTORICAL_REFUND_RESUME_REVIEW",
                            now=checked_at,delay_seconds=_backoff_seconds(job.attempts))
                        return {"outcome":"STALE_AUTHORIZATION"}
                    try:
                        _assert_original_refund_resumable(conn, original, intent, fresh, checked_at)
                    except HTTPException:
                        fail_job_in_tx(conn,job,last_error="HISTORICAL_REFUND_RESUME_REVIEW",now=checked_at)
                        return {"outcome":"MANUAL_REVIEW"}
                    # Consume the permission BEFORE the external call. An interrupted
                    # send is query-only, including subsequent empty query receipts.
                    conn.execute("UPDATE refunds SET rejected_request=NULL,rejection_recovery_authorized=FALSE WHERE id=%s",(refund_pk,))
            sent_this_attempt=True
            res = pay_gw.create_refund(
                out_refund_no=snap["out_refund_no"],
                refund_fen=snap["requested_fen"],
                total_fen=snap["total_fen"],
                transaction_id=snap["transaction_id"] or None,
                out_trade_no=snap["out_trade_no"],
            )
    except WeChatPayError as exc:
        return _retry_refund_query(pg, job, refund_pk, "PROVIDER_ERROR", clock)

    now2 = clock.now_utc()
    if sent_this_attempt and res.http_status == 403 and res.data.get("code")=="NOT_ENOUGH":
        # Only a synchronous explicit rejection of THIS send can create this
        # fact. Query errors, malformed replies and channel absence never do.
        with pg.transaction("worker") as c:
            order=c.execute("SELECT * FROM orders WHERE id=%s FOR UPDATE",(snap["order_id"],)).fetchone()
            fresh=c.execute("SELECT * FROM refunds WHERE id=%s FOR UPDATE",(refund_pk,)).fetchone()
            lease=c.execute("SELECT * FROM background_jobs WHERE id=%s FOR UPDATE",(job.id,)).fetchone()
            if (fresh["status"] in {"PROCESSING","UNKNOWN_PENDING_QUERY"} and not fresh["wx_refund_id"]
                and not fresh["attribution_verified_at"] and _refund_identity(order,fresh)==snap["original_identity"]
                and fresh["rejected_request"] is None and not fresh["rejection_recovery_authorized"]):
                # No further dispatch is possible without this evidence and separate
                # operator approval. A stale sender may record its receipt, never
                # move the refund status, consume a new grant, or change the lease.
                c.execute("UPDATE refunds SET rejected_request=%s::jsonb WHERE id=%s",
                          (json.dumps(snap["original_identity"]),refund_pk))
                owns = (lease and lease["status"]=="RUNNING" and lease["lease_version"]==job.lease_version
                        and lease["lease_owner"]==job.lease_owner and lease["lease_until"]>now2)
                if owns:
                    c.execute("""UPDATE refunds SET status='UNKNOWN_PENDING_QUERY',last_error='NOT_ENOUGH',
                              updated_at=%s WHERE id=%s""",(now2,refund_pk))
                    _reschedule_refund_job_in_tx(c,job,fresh,reason="NOT_ENOUGH",now=now2,delay_seconds=_backoff_seconds(job.attempts))
                c.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,reason,created_at)
                          VALUES('WORKER',%s,'REFUND_CHANNEL_REJECTED','REFUND',%s,'NOT_ENOUGH',%s)""",
                          (job.lease_owner,snap["out_refund_no"],now2))
                return {"outcome":"REJECTED_AWAITING_ORIGINAL_REVIEW" if owns else "REJECTION_RECORDED_AFTER_HANDOFF"}
            return {"outcome":"REFUND_CHANGED_DURING_QUERY"}
    if res.http_status not in (200, 201):
        return _retry_refund_query(pg, job, refund_pk, safe_financial_reason(str(res.data.get("code") or "")) or "PROVIDER_ERROR", clock)

    amt = res.data.get("amount") if isinstance(res.data.get("amount"), dict) else {}
    with pg.transaction("worker") as conn:
        return apply_refund_fact_in_tx(
            conn,
            refund_id=snap["refund_pk"],
            source="QUERY",
            wx_status=str(res.data.get("status") or "PROCESSING"),
            wx_refund_id=str(res.data.get("refund_id") or "").strip(),
            wx_out_refund_no=str(res.data.get("out_refund_no") or "").strip(),
            wx_tx_id=str(res.data.get("transaction_id") or "").strip(),
            wx_out_trade_no=str(res.data.get("out_trade_no") or "").strip(),
            wx_currency=str(amt.get("currency") or "").strip().upper(),
            wx_total_fen=amt.get("total"),
            wx_refund_fen=amt.get("refund"),
            channel_customer_refund_fen=amt.get("payer_refund"),
            channel_event_at=_channel_event_time(res.data.get("success_time")),
            raw_body=res.raw_body,
            cfg=cfg,
            now=now2,
            job=job,
        )


def _retry_refund_query(
    pg: PgDatabase, job: ClaimedJob, refund_id: int, reason: str, clock: Clock,
) -> dict[str, Any]:
    reason = safe_financial_reason(reason)
    now = clock.now_utc()
    with pg.transaction("worker") as conn:
        meta = conn.execute("SELECT order_id FROM refunds WHERE id = %s", (refund_id,)).fetchone()
        if meta is None:
            complete_job_in_tx(conn, job, now=now)
            return {"outcome": "MISSING"}
        conn.execute("SELECT id FROM orders WHERE id = %s FOR UPDATE", (meta["order_id"],))
        ref = conn.execute("SELECT * FROM refunds WHERE id = %s FOR UPDATE", (refund_id,)).fetchone()
        if not (ref is not None):
            raise RuntimeError("REFUND_RECORD_MISSING")
        if ref["status"] in ("SUCCESS", "MANUAL_COMPLETED", "CLOSED", "SHORT_REFUND_REVIEW", "ABNORMAL"):
            complete_job_in_tx(conn, job, now=now)
            return {"outcome": ref["status"]}
        delay = 21600 if job.job_type == "REFUND_RECONCILE_SLOW" else _backoff_seconds(job.attempts)
        ok, exhausted = _reschedule_refund_job_in_tx(
            conn, job, ref, reason=reason, now=now, delay_seconds=delay,
        )
        if not ok:
            return {"outcome": "STALE_LEASE"}
        conn.execute(
            "UPDATE refunds SET status = 'UNKNOWN_PENDING_QUERY', last_error = %s, updated_at = %s WHERE id = %s",
            (reason, now, refund_id),
        )
        return {"outcome": "UNKNOWN_PENDING_QUERY" if exhausted else "RETRY", "error": reason}


def recheck_exhausted_residual_unfreeze(pg,pay_gw,cfg,clock,*,out_trade_no,operator_id):
    """Ask about the same submitted UF order, never dispatch, close, or infer from absence."""
    now=clock.now_utc()
    def locked(c):
        order=c.execute("SELECT * FROM orders WHERE out_trade_no=%s FOR UPDATE",(out_trade_no,)).fetchone()
        if not order:
            raise HTTPException(404,"原单不存在")
        _require_original_paid_order(order,cfg,pay_gw)
        intent=c.execute("SELECT * FROM profit_sharing_intents WHERE order_id=%s FOR UPDATE",
                        (order["id"],)).fetchone()
        return order,intent

    with pg.transaction("api") as c:
        order,intent=locked(c)
        if not _unfreeze_pending(intent):
            if intent and (intent["unfreeze_executed"] or intent["unfreeze_channel_closed_at"]):
                return {"outcome":"ALREADY_RECONCILED"}
            raise HTTPException(409,"未找到已经提交的原解冻单，不发送任何新请求")
        task=c.execute("""SELECT status FROM background_jobs WHERE dedupe_key=%s
                         AND job_type='PROFIT_SHARE_UNFREEZE' FOR UPDATE""",
                         ("split_unfreeze:"+out_trade_no,)).fetchone()
        tx=order["transaction_id"]
        original=intent["unfreeze_out_order_no"]
        if (not task or task["status"]!="FAILED" or not tx or intent["transaction_id"] != tx
            or original!="UF_"+out_trade_no):
            raise HTTPException(409,"不在同一原解冻单待核范围")
        recent=c.execute("""SELECT 1 FROM audit_events WHERE event_type='UNFREEZE_RECHECK_STARTED'
                 AND resource_type='ORDER' AND resource_id=%s AND created_at>%s LIMIT 1""",
                 (out_trade_no,now-timedelta(seconds=30))).fetchone()
        if recent:
            raise HTTPException(429,"请隔 30 秒后再次查原解冻单")
        c.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,
                    resource_id,reason,created_at) VALUES('ADMIN',%s,'UNFREEZE_RECHECK_STARTED','ORDER',
                    %s,'QUERY_ORIGINAL_ONLY',%s)""",(operator_id,out_trade_no,now))

    try:
        res=pay_gw.query_profitsharing(transaction_id=tx,out_order_no=original)
    except WeChatPayError:
        return {"outcome":"UNFREEZE_STILL_UNKNOWN"}
    with pg.transaction("api") as c:
        current,target=locked(c)
        if not _unfreeze_pending(target) or target["id"]!=intent["id"] or (
            current["transaction_id"],target["transaction_id"],target["unfreeze_out_order_no"]
        )!=(tx,tx,original):
            return {"outcome":"UNFREEZE_RECORD_CHANGED"}
        now=clock.now_utc()
        outcome = _apply_residual_terminal(c, current, target, res, now=now)
        if outcome is None:
            return {"outcome":"UNFREEZE_STILL_UNKNOWN"}
        c.execute("""UPDATE background_jobs SET status='SUCCEEDED',needs_escalation=FALSE,updated_at=%s
                     WHERE dedupe_key=%s AND job_type='PROFIT_SHARE_UNFREEZE' AND status='FAILED'""",
                  (now,"split_unfreeze:"+out_trade_no))
        c.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,reason,created_at)
                 VALUES('ADMIN',%s,'UNFREEZE_ORIGINAL_TERMINAL','ORDER',%s,%s,%s)""",
                  (operator_id,out_trade_no,outcome,now))
        return {"outcome":outcome}


_RESUME_REASONS = {
    "REFUND_WAITING_FOR_UNFREEZE": "VERIFIED_UNFREEZE_HOLD_CLEARED",
    "REFUND_ORIGINAL_UNVERIFIED": "VERIFIED_HISTORICAL_ORIGINAL_PAYMENT",
}


def _refund_identity(order, refund):
    # Freeze the original merchant, scope, transaction, identifier and amount.
    return {"appid":order["payment_appid"],"mchid":order["payment_mchid"],"out_trade_no":order["out_trade_no"],
            "transaction_id":order["transaction_id"],"out_refund_no":refund["out_refund_no"],
            "total_fen":int(order["amount_fen"]),"refund_fen":int(refund["requested_fen"]),"currency":"CNY"}


def _refund_resume_record(conn, out_refund_no):
    return conn.execute("""SELECT 1 FROM audit_events
        WHERE event_type='RESUME_UNUSED_REFUND' AND resource_type='REFUND' AND resource_id=%s
        LIMIT 1""", (out_refund_no,)).fetchone()


def _assert_original_refund_resumable(c, order, intent, refund, now):
    """Revalidate under the same order lock before authorization and first send."""
    order_id = order["id"]
    appeal = c.execute("""SELECT order_id, status, approved_refund_fen, exceeds_365_days
        FROM after_sales_appeals WHERE id=%s""", (refund["appeal_id"],)).fetchone()
    if (
        not appeal or appeal["order_id"] != order_id or appeal["status"] != "APPROVED_REFUND"
        or appeal["approved_refund_fen"] != refund["requested_fen"]
    ):
        raise HTTPException(409, "核准记录与原退款金额不一致，保留原单待核")
    if appeal["exceeds_365_days"] or now - order["paid_at"] > timedelta(days=365):
        raise HTTPException(409, "原交易已超过微信退款时限，请人工核查，不发送退款")
    if _unfreeze_pending(intent):
        raise HTTPException(409, "渠道解冻仍待核实，继续保留原核准额度")
    if intent and intent["status"] not in ("SUCCESS", "CANCELLED", "UNFROZEN") and (
        intent["status"] == "PROCESSING" or intent["request_dispatched"]
    ):
        raise HTTPException(409, "分账仍在途或结果未核清，继续保留原核准额度")
    if _has_open_refund(c, order_id, exclude_refund_id=refund["id"]):
        raise HTTPException(409, "同一原单另有在途或待核退款，不可同时续办")
    if refund["requested_fen"] + _compute_committed_refund_fen(
        c, order_id, exclude_refund_id=refund["id"]
    ) > order["amount_fen"]:
        raise HTTPException(409, "原核准金额超过剩余可退额度，保留原单待核")


def resume_original_refund(pg, pay_gw, cfg, clock, *, out_refund_no, operator_id):
    """Explicitly resume the same verifiably unsent, already-approved refund."""
    with pg.transaction("api") as c:
        meta = c.execute("SELECT order_id FROM refunds WHERE out_refund_no=%s", (out_refund_no,)).fetchone()
        if not meta:
            raise HTTPException(404, "退款单不存在")
        order_id = meta["order_id"]
        order = c.execute("SELECT * FROM orders WHERE id=%s FOR UPDATE", (order_id,)).fetchone()
        intent = c.execute("SELECT * FROM profit_sharing_intents WHERE order_id=%s FOR UPDATE", (order_id,)).fetchone()
        refund = c.execute("SELECT * FROM refunds WHERE out_refund_no=%s FOR UPDATE", (out_refund_no,)).fetchone()
        _require_original_paid_order(order, cfg, pay_gw)
        if refund["rejected_request"] is not None:
            now=clock.now_utc()
            if (refund["channel"]!="WECHAT_API" or refund["status"] not in {"PROCESSING","UNKNOWN_PENDING_QUERY"}
                    or refund["wx_refund_id"] or refund["attribution_verified_at"]
                    or refund["rejected_request"]!=_refund_identity(order,refund)):
                raise HTTPException(409,"原退款状态或参数已变化，仅核查原单")
            _assert_original_refund_resumable(c,order,intent,refund,now)
            task=c.execute("""SELECT * FROM background_jobs WHERE job_type='REFUND_EXECUTE' AND dedupe_key=%s
                              FOR UPDATE""",("refund:"+out_refund_no,)).fetchone()
            if not task or task["payload_json"].get("refund_id")!=refund["id"] or task["payload_json"].get("out_refund_no")!=out_refund_no:
                raise HTTPException(409,"原退款任务不匹配")
            # A spent pending task or an expired last lease is not an active queue.
            now=clock.now_utc()
            live_lease=(task["status"]=="RUNNING" and task["lease_until"] is not None and task["lease_until"]>now)
            claimable=(task["attempts"]<task["max_attempts"] and (
                task["status"]=="PENDING" or (task["status"]=="RUNNING" and task["lease_until"] is not None)))
            if refund["rejection_recovery_authorized"] and (live_lease or claimable):
                return {"outcome":"ALREADY_QUEUED_ORIGINAL_REFUND"}
            if live_lease or task["status"] not in {"FAILED","PENDING","RUNNING","SUCCEEDED"}:
                raise HTTPException(409,"原退款正在核实或已完成")
            c.execute("UPDATE refunds SET rejection_recovery_authorized=TRUE WHERE id=%s",(refund["id"],))
            c.execute("""UPDATE background_jobs SET status='PENDING',lease_owner='',lease_until=NULL,
                      run_after=%s,updated_at=%s,max_attempts=GREATEST(max_attempts,attempts+3),needs_escalation=FALSE
                      WHERE id=%s""",(now,now,task["id"]))
            c.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,reason,created_at)
                      VALUES('ADMIN',%s,'AUTHORIZE_ORIGINAL_REFUND_RECOVERY','REFUND',%s,'NOT_ENOUGH',%s)""",
                      (operator_id,out_refund_no,now))
            return {"outcome":"QUEUED_ORIGINAL_REFUND"}
        if (
            (refund["channel"], refund["status"]) != ("WECHAT_API", "PENDING")
            or refund["external_dispatched"] or refund["wx_refund_id"] or refund["attribution_verified_at"]
        ):
            raise HTTPException(409, "该退款不能作为未外发退款续办；已发或不明只查原退款单")

        key = "refund:" + out_refund_no
        job = c.execute("""SELECT id, job_type, payload_json, status, last_error
            FROM background_jobs WHERE dedupe_key=%s FOR UPDATE""", (key,)).fetchone()
        payload = {"refund_id": int(refund["id"]), "out_refund_no": out_refund_no}
        if not job or job["job_type"] != "REFUND_EXECUTE" or job["payload_json"] not in (
            payload, {**payload, "historical_resume": True}
        ):
            raise HTTPException(409, "未找到对应原退款任务，不可新增或替换退款单")
        if _refund_resume_record(c, out_refund_no):
            if job["status"] in ("PENDING", "RUNNING"):
                return {"outcome": "ALREADY_QUEUED_ORIGINAL_REFUND"}
            raise HTTPException(409, "原退款已续办过，请核查原任务，不重复续办")
        reason = _RESUME_REASONS.get(refund["last_error"])
        if not reason or job["status"] != "FAILED" or job["last_error"] != refund["last_error"]:
            raise HTTPException(409, "原退款不在可续办的已阻塞状态")

        now = clock.now_utc()
        _assert_original_refund_resumable(c, order, intent, refund, now)
        enqueue_job(c, job_type="REFUND_EXECUTE", dedupe_key=key, payload=payload, run_after=now,
                    now=now, allow_reopen_failed=True, extend_attempts_on_resume=3)
        if reason == "VERIFIED_HISTORICAL_ORIGINAL_PAYMENT":
            # Save the single-send policy in the existing exact job before an
            # executor can see it. This does not alter any outbound refund data.
            c.execute("""UPDATE background_jobs SET payload_json=
                payload_json || '{"historical_resume": true}'::jsonb WHERE id=%s""", (job["id"],))
        c.execute("UPDATE refunds SET last_error='',updated_at=%s WHERE id=%s", (now, refund["id"]))
        c.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,reason,created_at)
                     VALUES('ADMIN',%s,'RESUME_UNUSED_REFUND','REFUND',%s,%s,%s)""",
                  (operator_id, out_refund_no, reason, now))
        return {"outcome": "QUEUED_ORIGINAL_REFUND"}


def reconcile_refund_now(
    pg: PgDatabase,
    pay_gw: WeChatPayGateway,
    cfg: HopeSettings,
    clock: Clock,
    *,
    out_refund_no: str,
    operator_id: str,
) -> dict[str, Any]:
    """Fix R05: Actionable admin/operator query reconciliation for UNKNOWN_PENDING_QUERY / slow refunds."""
    with pg.transaction("api") as conn:
        ref = conn.execute("SELECT r.id,r.channel,r.status,r.external_dispatched,o.payment_appid,o.payment_mchid,o.channel_payment_verified,o.paid_at,o.anomaly_reason FROM refunds r JOIN orders o ON o.id=r.order_id WHERE r.out_refund_no = %s", (out_refund_no,)).fetchone()
        if ref is None:
            raise HTTPException(404, "退款单不存在")
        if ref["channel"] != "WECHAT_API":
            raise HTTPException(400, "非微信通道退款单，无需微信查单对账")
        _require_original_paid_order(ref,cfg,pay_gw)
        if not ref["external_dispatched"]:
            raise HTTPException(409,"该退款尚未发送，无需查微信")
        refund_id = int(ref["id"])

    try:
        res = pay_gw.query_refund(out_refund_no=out_refund_no)
    except WeChatPayError as exc:
        raise HTTPException(502, f"查询微信退款单失败：{exc}") from exc
    if res.http_status not in (200, 201):
        raise HTTPException(502, f"微信退款查单返回异常状态：HTTP {res.http_status}")

    amt = res.data.get("amount") if isinstance(res.data.get("amount"), dict) else {}
    now = clock.now_utc()
    with pg.transaction("api") as conn:
        out = apply_refund_fact_in_tx(
            conn,
            refund_id=refund_id,
            source="QUERY",
            wx_status=str(res.data.get("status") or "PROCESSING"),
            wx_refund_id=str(res.data.get("refund_id") or "").strip(),
            wx_out_refund_no=str(res.data.get("out_refund_no") or "").strip(),
            wx_tx_id=str(res.data.get("transaction_id") or "").strip(),
            wx_out_trade_no=str(res.data.get("out_trade_no") or "").strip(),
            wx_currency=str(amt.get("currency") or "").strip().upper(),
            wx_total_fen=amt.get("total"),
            wx_refund_fen=amt.get("refund"),
            channel_customer_refund_fen=amt.get("payer_refund"),
            channel_event_at=_channel_event_time(res.data.get("success_time")),
            raw_body=res.raw_body,
            cfg=cfg,
            now=now,
            job=None,
        )
        if out.get("outcome") in ("PROCESSING", "UNKNOWN_PENDING_QUERY"):
            _schedule_slow_refund_reconcile(conn, refund_id=refund_id, out_refund_no=out_refund_no, now=now, delay_hours=1)
        conn.execute(
            """
            INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
            VALUES ('ADMIN', %s, 'MANUAL_REFUND_RECONCILE', 'REFUND', %s, %s, %s)
            """,
            (operator_id, out_refund_no, str(out.get("outcome", "")), now),
        )
        return out


def handle_refund_notify_resource(
    pg: PgDatabase,
    cfg: HopeSettings,
    clock: Clock,
    *,
    resource: dict[str, Any],
) -> dict[str, Any]:
    """Shared entrypoint for /api/pay/refund-notify using apply_refund_fact_in_tx (C01/C02/C03/I02)."""
    out_refund_no = str(resource.get("out_refund_no") or "").strip()
    if not out_refund_no:
        raise HTTPException(400, "退款回调缺少 out_refund_no")
    amt = resource.get("amount") if isinstance(resource.get("amount"), dict) else {}
    now = clock.now_utc()
    with pg.transaction("notify") as conn:
        ref = conn.execute("SELECT id FROM refunds WHERE out_refund_no = %s", (out_refund_no,)).fetchone()
        if ref is None:
            return {"outcome": "NOT_FOUND"}
        return apply_refund_fact_in_tx(
            conn,
            refund_id=int(ref["id"]),
            source="NOTIFY",
            wx_status=str(resource.get("refund_status") or "PROCESSING"),
            wx_mchid=str(resource.get("mchid") or "").strip(),
            wx_refund_id=str(resource.get("refund_id") or "").strip(),
            wx_out_refund_no=out_refund_no,
            wx_tx_id=str(resource.get("transaction_id") or "").strip(),
            wx_out_trade_no=str(resource.get("out_trade_no") or "").strip(),
            wx_currency=str(amt.get("currency") or "").strip().upper(),
            wx_total_fen=amt.get("total"),
            wx_refund_fen=amt.get("refund"),
            channel_customer_refund_fen=amt.get("payer_refund"),
            channel_event_at=_channel_event_time(resource.get("success_time")),
            raw_body=json.dumps(resource, ensure_ascii=False)[:1000],
            cfg=cfg,
            now=now,
            job=None,
        )


def recheck_original_split(pg,pay_gw,cfg,clock,*,out_trade_no,operator_id):
    """Read the original split only; never issue payment or assume a 404 is terminal."""
    def load(c, lock=False):
        suffix=" FOR UPDATE" if lock else ""
        order=c.execute("SELECT * FROM orders WHERE out_trade_no=%s"+suffix,(out_trade_no,)).fetchone()
        intent=c.execute("SELECT * FROM profit_sharing_intents WHERE order_id=%s"+suffix,(order["id"],)).fetchone() if order else None
        if not intent or not intent["request_dispatched"]:
            raise HTTPException(409,"没有已发出的原分账可供核对")
        if not _split_scope_verified(order,intent,cfg,pay_gw):
            raise HTTPException(409,"原支付渠道或实付凭证未核清")
        return order,intent
    with pg.transaction("api") as c:
        order,intent=load(c)
    try: res=pay_gw.query_profitsharing(transaction_id=intent["transaction_id"],out_order_no=intent["out_order_no"])
    except WeChatPayError: raise HTTPException(409,"未能核实原分账，不会重新发款") from None
    if res.http_status!=200 or not isinstance(res.data,dict):
        raise HTTPException(409,"尚未取得明确的原分账结果，不会重新发款")
    with pg.transaction("api") as c:
        order,intent=load(c,True)
        outcome,detail,provider,reason=_verify_receiver_success(res.data,expected_tx_id=intent["transaction_id"],
            expected_out_order_no=intent["out_order_no"],expected_openid=intent["receiver_openid"],expected_amount=intent["amount_fen"])
        if outcome not in ("SUCCESS","FAILED"):
            raise HTTPException(409,"原分账凭证未核清或尚在途")
        c.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,reason,created_at)
                VALUES('ADMIN',%s,'RECHECK_ORIGINAL_SPLIT','ORDER',%s,%s,%s)""",(operator_id,out_trade_no,outcome,clock.now_utc()))
        return apply_profit_share_fact_in_tx(c,order_id=order["id"],source="ADMIN_RECONCILE",outcome=outcome,
            channel_event_at=_receiver_event_time(res.data,detail,intent["receiver_openid"]) if outcome=="SUCCESS" else None,
            wx_order_id=provider,detail_id=detail,reason=reason,channel_details=res.data,now=clock.now_utc())


def authorize_closed_refund_followup(pg, pay_gw, cfg, clock, *, out_refund_no, operator_id):
    """Verify the original closed channel attempt anew, then transfer only its
    existing approval to manual handling. This endpoint never sends money."""
    with pg.transaction("api") as c:
        ref=c.execute("SELECT * FROM refunds WHERE out_refund_no=%s",(out_refund_no,)).fetchone()
        if not ref:
            raise HTTPException(404,"退款单不存在")
        order=c.execute("SELECT * FROM orders WHERE id=%s",(ref["order_id"],)).fetchone()
        _require_original_paid_order(order,cfg,pay_gw)
        if ref["closed_manual_authorized_at"] and ref["status"]=="CLOSED":
            return {"outcome":"MANUAL_CHANNEL_REQUIRED"}
        if (ref["channel"],ref["status"])!=("WECHAT_API","CLOSED") or not ref["external_dispatched"] or not ref["attribution_verified_at"]:
            raise HTTPException(409,"须先核实原退款已在微信关闭")
    try:
        response=pay_gw.query_refund(out_refund_no=out_refund_no)
    except WeChatPayError:
        raise HTTPException(409,"尚不能核实原退款终态") from None
    data=response.data if isinstance(response.data,dict) else {}
    amount=data.get("amount") if isinstance(data.get("amount"),dict) else {}
    if response.http_status!=200 or data.get("status")!="CLOSED":
        raise HTTPException(409,"未核实微信原退款关闭，不得转人工")
    now=clock.now_utc()
    with pg.transaction("api") as c:
        order=c.execute("SELECT * FROM orders WHERE id=%s FOR UPDATE",(ref["order_id"],)).fetchone()
        intent=c.execute("SELECT * FROM profit_sharing_intents WHERE order_id=%s FOR UPDATE",(order["id"],)).fetchone()
        ref=c.execute("SELECT * FROM refunds WHERE out_refund_no=%s FOR UPDATE",(out_refund_no,)).fetchone()
        if ref["closed_manual_authorized_at"] and ref["status"]=="CLOSED":
            return {"outcome":"MANUAL_CHANNEL_REQUIRED"}
        _require_original_paid_order(order,cfg,pay_gw)
        if (ref["channel"],ref["status"])!=("WECHAT_API","CLOSED") or not ref["wx_refund_id"] or not ref["attribution_verified_at"] or _validate_refund_attribution(
            source="QUERY",norm_status="CLOSED",order=order,ref=ref,cfg=cfg,wx_mchid="",
            wx_refund_id=data.get("refund_id"),wx_out_refund_no=data.get("out_refund_no"),
            wx_tx_id=data.get("transaction_id"),wx_out_trade_no=data.get("out_trade_no"),
            wx_currency=amount.get("currency"),wx_total_fen=amount.get("total"),wx_refund_fen=amount.get("refund")):
            raise HTTPException(409,"原退款身份或金额不匹配，不得转人工")
        approval=c.execute("SELECT * FROM after_sales_appeals WHERE id=%s FOR UPDATE",(ref["appeal_id"],)).fetchone()
        if (not approval or approval["status"]!="APPROVED_REFUND" or approval["order_id"]!=order["id"]
            or approval["approved_refund_fen"]!=ref["requested_fen"] or _unfreeze_pending(intent)
            or (intent and intent["status"] not in {"SUCCESS","CANCELLED","UNFROZEN"} and intent["request_dispatched"])
            or _has_open_refund(c,order["id"],exclude_refund_id=ref["id"])
            or _compute_committed_refund_fen(c,order["id"],exclude_refund_id=ref["id"])+ref["requested_fen"]>order["amount_fen"]):
            raise HTTPException(409,"原核准资格或在途资金尚待核对")
        c.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,reason,metadata_json,created_at)
            VALUES('ADMIN',%s,'VERIFIED_CLOSED_TO_MANUAL','REFUND',%s,'ORIGINAL_CHANNEL_CLOSED',%s::jsonb,%s)""",
            (operator_id,out_refund_no,json.dumps({"original_channel":"WECHAT_API","wx_refund_id":ref["wx_refund_id"],
                "original_status":"CLOSED","verified_at":ref["attribution_verified_at"].isoformat(),"amount_fen":ref["requested_fen"]}),now))
        c.execute("""UPDATE refunds SET closed_manual_authorized_at=%s,updated_at=%s
                     WHERE id=%s""",(now,now,ref["id"]))
        c.execute("UPDATE after_sales_appeals SET status='MANUAL_CHANNEL_REQUIRED',updated_at=%s WHERE id=%s",(now,approval["id"]))
    return {"outcome":"MANUAL_CHANNEL_REQUIRED"}


def complete_manual_offline_refund(
    pg: PgDatabase,
    clock: Clock,
    *,
    out_refund_no: str,
    actual_refund_fen: int,
    manual_voucher: str,
    operator_id: str,
    cfg: HopeSettings | None = None,
) -> dict[str, Any]:
    """Fix C03 & I07: require exact match with approved requested_fen; record order absorbed commission on completion."""
    now = clock.now_utc()
    voucher = manual_voucher.strip()[:500]
    if not voucher:
        raise HTTPException(400, "人工渠道退款必须留存人工凭证号/说明")

    with pg.transaction("api") as conn:
        ref_meta = conn.execute("SELECT id, order_id FROM refunds WHERE out_refund_no = %s", (out_refund_no,)).fetchone()
        if ref_meta is None:
            raise HTTPException(404, "退款单不存在")

        order = conn.execute("SELECT * FROM orders WHERE id = %s FOR UPDATE", (ref_meta["order_id"],)).fetchone()
        ref = conn.execute("SELECT * FROM refunds WHERE id = %s FOR UPDATE", (ref_meta["id"],)).fetchone()
        if not (order is not None and ref is not None):
            raise RuntimeError("REFUND_ORDER_MISSING")

        if ref["channel"] != "MANUAL_OFFLINE" and not (ref["closed_manual_authorized_at"] and ref["status"] in ("CLOSED","MANUAL_COMPLETED")):
            raise HTTPException(409, "仅人工渠道退款单可执行线下结案")
        if ref["status"] in ("MANUAL_COMPLETED", "SUCCESS"):
            if int(ref["actual_refund_fen"] or 0) == int(actual_refund_fen) and ref["manual_voucher"] == voucher:
                return _serialize_refund(ref)
            raise HTTPException(409, "该人工退款单已结案，禁止改写已完成记录")
        _require_original_paid_order(order,cfg or pg.settings)
        if _refund_blocked_by_unfreeze(conn,int(order["id"])):
            raise HTTPException(409,"未确认原单解冻终态，不可录入线下退款")
        if int(actual_refund_fen) != int(ref["requested_fen"]):
            raise HTTPException(
                400,
                f"实际人工退款金额({actual_refund_fen}分)必须与核准退款金额({ref['requested_fen']}分)完全一致；如存在差额请走差额复核流程",
            )

        prior_committed = _compute_committed_refund_fen(conn, int(order["id"]), exclude_refund_id=int(ref["id"]))
        if prior_committed + int(actual_refund_fen) > int(order["amount_fen"]):
            raise HTTPException(409, "累计退款总额超过订单金额")

        conn.execute(
            """
            UPDATE refunds
            SET status = 'MANUAL_COMPLETED',
                company_absorbed_commission_fen = 0,
                actual_refund_fen = %s,
                manual_voucher = %s,
                succeeded_at = %s,
                updated_at = %s
            WHERE id = %s
            """,
            (int(actual_refund_fen), voucher, now, now, ref["id"]),
        )
        _record_order_absorbed_commission_if_split_succeeded(conn, order, int(ref["id"]), now)

        total_done = int(
            conn.execute(
                "SELECT COALESCE(SUM(actual_refund_fen), 0) AS s FROM refunds WHERE order_id = %s AND status IN ('SUCCESS', 'MANUAL_COMPLETED')",
                (order["id"],),
            ).fetchone()["s"]
        )
        if total_done >= int(order["amount_fen"]):
            finish_full_refund(conn, order, now)
        if ref["appeal_id"]:
            conn.execute(
                "UPDATE after_sales_appeals SET status = 'COMPLETED', updated_at = %s WHERE id = %s",
                (now, ref["appeal_id"]),
            )
        fresh=conn.execute("SELECT * FROM orders WHERE id=%s",(order["id"],)).fetchone()
        if fresh["pay_status"]!="ANOMALY_REVIEW":
            _resume_split_after_hold_cleared(conn, fresh, cfg, now)
        conn.execute(
            """
            INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
            VALUES ('ADMIN', %s, 'MANUAL_REFUND_COMPLETED', 'REFUND', %s, %s, %s)
            """,
            (operator_id, out_refund_no, voucher, now),
        )
        updated = conn.execute("SELECT * FROM refunds WHERE id = %s", (ref["id"],)).fetchone()
        return _serialize_refund(updated)


def _serialize_appeal(row: Any) -> dict[str, Any]:
    return {
        "appeal_no": row["appeal_no"],
        "order_id": int(row["order_id"]),
        "reason_code": row["reason_code"],
        "reason_detail": row["reason_detail"],
        "status": row["status"],
        "exceeds_365_days": bool(row["exceeds_365_days"]),
        "reviewer_id": row["reviewer_id"],
        "resolution_note": row["resolution_note"],
        "approved_refund_fen": row["approved_refund_fen"],
        "reviewed_at": row["reviewed_at"].isoformat() if row.get("reviewed_at") else None,
        "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
    }


def _serialize_refund(row: Any) -> dict[str, Any]:
    return {
        "out_refund_no": row["out_refund_no"],
        "wx_refund_id": row["wx_refund_id"],
        "order_id": int(row["order_id"]),
        "channel": row["channel"],
        "requested_fen": int(row["requested_fen"]),
        "actual_refund_fen": row["actual_refund_fen"],
        "split_already_succeeded": bool(row["split_already_succeeded"]),
        "company_absorbed_commission_fen": int(row["company_absorbed_commission_fen"]),
        "status": row["status"],
        "manual_voucher": row["manual_voucher"],
        "requested_at": row["requested_at"].isoformat() if row.get("requested_at") else None,
        "succeeded_at": row["succeeded_at"].isoformat() if row.get("succeeded_at") else None,
    }
