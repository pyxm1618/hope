from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException

from ..wechat_pay import WeChatPayError, WeChatPayGateway, translate_wx_split_error
from .clock import Clock
from .config import COMMISSION_RULE_VERSION, FIXED_COMMISSION_FEN, HopeSettings
from .jobs import (
    ClaimedJob,
    complete_job_in_tx,
    enqueue_job,
    fail_job_in_tx,
    pause_job_by_dedupe_key,
    reschedule_job_in_tx,
)
from .pg import PgDatabase

RETRYABLE_WX_CODES = {"ORDER_NOT_READY", "PROCESSING", "FREQUENCY_LIMITED", "SYSTEMERROR", "RATELIMIT_EXCEEDED"}
OPEN_APPEAL_STATUSES = ("SUBMITTED", "UNDER_REVIEW", "APPROVED_REFUND", "MANUAL_CHANNEL_REQUIRED")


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
        (order_id, intent_id, out_trade_no, out_order_no, action, http_status, response_body[:4000], now),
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

    if not wx_tx or wx_tx != expected_tx_id:
        return "MISMATCH", "", wx_order_id, f"TX_MISMATCH:{wx_tx or 'MISSING'}"
    if not wx_out or wx_out != expected_out_order_no:
        return "MISMATCH", "", wx_order_id, f"OUT_ORDER_NO_MISMATCH:{wx_out or 'MISSING'}"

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
    if raw_amount is None or isinstance(raw_amount, bool):
        return "MISMATCH", "", wx_order_id, "MISSING_RECEIVER_AMOUNT"
    rec_amount = int(raw_amount)
    rec_result = str(matched.get("result") or "").upper()
    detail_id = str(matched.get("detail_id") or "").strip()
    fail_reason = str(matched.get("fail_reason") or "").strip()

    if rec_amount != expected_amount:
        return "MISMATCH", detail_id, wx_order_id, f"AMOUNT_MISMATCH:{rec_amount}!={expected_amount}"

    if rec_result == "SUCCESS":
        if not detail_id:
            return "MISMATCH", "", wx_order_id, "MISSING_RECEIVER_DETAIL_ID"
        return "SUCCESS", detail_id, wx_order_id, ""
    if rec_result == "PENDING":
        return "PROCESSING", detail_id, wx_order_id, "RECEIVER_PENDING"
    if rec_result == "CLOSED":
        return "FAILED", detail_id, wx_order_id, fail_reason or "RECEIVER_CLOSED"
    return "MISMATCH", detail_id, wx_order_id, f"UNKNOWN_RECEIVER_RESULT:{rec_result}"


def _has_open_financial_holds(conn: Any, order_id: int) -> bool:
    """Fix I07: check BOTH in-flight/unknown refunds AND any open appeals on this order."""
    has_ref = (
        conn.execute(
            """
            SELECT 1 FROM refunds
            WHERE order_id = %s
              AND status IN ('PENDING', 'PROCESSING', 'UNKNOWN_PENDING_QUERY', 'SHORT_REFUND_REVIEW')
            LIMIT 1
            """,
            (order_id,),
        ).fetchone()
        is not None
    )
    if has_ref:
        return True
    has_ap = (
        conn.execute(
            "SELECT 1 FROM after_sales_appeals WHERE order_id = %s AND status = ANY(%s) LIMIT 1",
            (order_id, list(OPEN_APPEAL_STATUSES)),
        ).fetchone()
        is not None
    )
    return has_ap


def _compute_committed_refund_fen(conn: Any, order_id: int, *, exclude_refund_id: int | None = None) -> int:
    """
    Fix C04: Unknown/in-flight/dispatched-abnormal refunds MUST keep their reservation
    so total committed refunds can NEVER exceed order.amount_fen!
    Only verified CLOSED or never-dispatched ABNORMAL rows release reservation.
    """
    sql = """
        SELECT COALESCE(SUM(
            CASE
                WHEN status IN ('SUCCESS', 'MANUAL_COMPLETED') THEN COALESCE(actual_refund_fen, requested_fen)
                WHEN status IN ('PENDING', 'PROCESSING', 'UNKNOWN_PENDING_QUERY', 'SHORT_REFUND_REVIEW') THEN requested_fen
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


def execute_profit_share_job(
    pg: PgDatabase,
    pay_gw: WeChatPayGateway,
    cfg: HopeSettings,
    clock: Clock,
    job: ClaimedJob,
) -> dict[str, Any]:
    order_id = int(job.payload["order_id"])
    now = clock.now_utc()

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

        if not in_flight:
            if intent["status"] == "PAUSED" or order["pay_status"] != "PAID":
                conn.execute(
                    """
                    UPDATE background_jobs
                    SET status = 'PAUSED', lease_until = NULL, updated_at = %s
                    WHERE id = %s AND lease_version = %s
                    """,
                    (now, job.id, job.lease_version),
                )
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
            effective_remaining_fen = int(order["amount_fen"]) - completed_refunded
            ratio_cap = (effective_remaining_fen * cfg.merchant_max_split_bps) // 10000
            if (
                intent["rule_version"] != COMMISSION_RULE_VERSION
                or int(intent["amount_fen"]) != FIXED_COMMISSION_FEN
                or ratio_cap < FIXED_COMMISSION_FEN
            ):
                reason = f"CAP_OR_RULE_VIOLATION:remaining={effective_remaining_fen},ratio_cap={ratio_cap}"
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
        if not in_flight:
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

    action_logs: list[tuple[str, int, str]] = []
    try:
        if snap["in_flight"]:
            res = pay_gw.query_profitsharing(
                transaction_id=snap["transaction_id"],
                out_order_no=snap["out_order_no"],
            )
            action_logs.append(("QUERY", res.http_status, res.raw_body))
            if res.http_status == 404 and str(res.data.get("code", "")).upper() == "RESOURCE_NOT_EXISTS":
                amt_res = pay_gw.query_profitsharing_amounts(transaction_id=snap["transaction_id"])
                action_logs.append(("QUERY_AMOUNTS", amt_res.http_status, amt_res.raw_body))
                if amt_res.http_status not in (200, 201) or "unsplit_amount" not in amt_res.data:
                    return _retry_or_escalate_split(
                        pg, job, snap, action_logs, f"UNSPLIT_AMOUNT_UNKNOWN:HTTP_{amt_res.http_status}", clock
                    )
                unsplit = int(amt_res.data["unsplit_amount"])
                if unsplit < FIXED_COMMISSION_FEN:
                    return _mark_manual_review(
                        pg, job, snap, action_logs, f"INSUFFICIENT_UNSPLIT_AMOUNT:{unsplit}", clock
                    )
                res = pay_gw.request_profitsharing(
                    transaction_id=snap["transaction_id"],
                    out_order_no=snap["out_order_no"],
                    receiver_openid=snap["receiver_openid"],
                    amount_fen=FIXED_COMMISSION_FEN,
                    description="HOPE跨年愿望推广佣金",
                )
                action_logs.append(("REQUEST", res.http_status, res.raw_body))
        else:
            amt_res = pay_gw.query_profitsharing_amounts(transaction_id=snap["transaction_id"])
            action_logs.append(("QUERY_AMOUNTS", amt_res.http_status, amt_res.raw_body))
            if amt_res.http_status not in (200, 201) or "unsplit_amount" not in amt_res.data:
                return _retry_or_escalate_split(
                    pg, job, snap, action_logs, f"UNSPLIT_AMOUNT_UNKNOWN:HTTP_{amt_res.http_status}", clock
                )
            unsplit = int(amt_res.data["unsplit_amount"])
            if unsplit < FIXED_COMMISSION_FEN:
                return _mark_manual_review(
                    pg, job, snap, action_logs, f"INSUFFICIENT_UNSPLIT_AMOUNT:{unsplit}", clock
                )
            res = pay_gw.request_profitsharing(
                transaction_id=snap["transaction_id"],
                out_order_no=snap["out_order_no"],
                receiver_openid=snap["receiver_openid"],
                amount_fen=FIXED_COMMISSION_FEN,
                description="HOPE跨年愿望推广佣金",
            )
            action_logs.append(("REQUEST", res.http_status, res.raw_body))
    except WeChatPayError as exc:
        action_logs.append(("ERROR", exc.status_code, str(exc)))
        return _retry_or_escalate_split(pg, job, snap, action_logs, str(exc), clock)

    now_done = clock.now_utc()
    if res.http_status not in (200, 201):
        code = str(res.data.get("code", "")).upper()
        msg = str(res.data.get("message", "") or res.raw_body)
        if code in RETRYABLE_WX_CODES or res.http_status >= 500 or res.http_status == 429:
            return _retry_or_escalate_split(pg, job, snap, action_logs, f"{code}:{msg}", clock)
        return _mark_manual_review(pg, job, snap, action_logs, f"{code}:{msg}", clock)

    outcome, detail_id, wx_order_id, reason = _verify_receiver_success(
        res.data,
        expected_tx_id=snap["transaction_id"],
        expected_out_order_no=snap["out_order_no"],
        expected_openid=snap["receiver_openid"],
        expected_amount=FIXED_COMMISSION_FEN,
    )

    with pg.transaction("worker") as conn:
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
                now=now_done,
            )
        if outcome == "SUCCESS":
            if complete_job_in_tx(conn, job, now=now_done):
                conn.execute(
                    """
                    UPDATE profit_sharing_intents
                    SET status = 'SUCCESS',
                        wx_order_id = COALESCE(NULLIF(%s, ''), wx_order_id),
                        wx_detail_id = COALESCE(NULLIF(%s, ''), wx_detail_id),
                        unfreeze_executed = TRUE,
                        receiver_success_at = COALESCE(receiver_success_at, %s),
                        last_error = '',
                        updated_at = %s
                    WHERE id = %s
                    """,
                    (wx_order_id, detail_id, now_done, now_done, snap["intent_id"]),
                )
        elif outcome == "PROCESSING":
            ok, exhausted = reschedule_job_in_tx(
                conn,
                job,
                run_after=now_done + timedelta(seconds=_backoff_seconds(job.attempts)),
                last_error=reason,
                now=now_done,
            )
            if ok:
                next_intent_status = "MANUAL_REVIEW" if exhausted else "PROCESSING"
                conn.execute(
                    """
                    UPDATE profit_sharing_intents
                    SET status = %s,
                        wx_order_id = COALESCE(NULLIF(%s, ''), wx_order_id),
                        last_error = %s,
                        updated_at = %s
                    WHERE id = %s
                    """,
                    (next_intent_status, wx_order_id, reason[:500], now_done, snap["intent_id"]),
                )
                if exhausted:
                    conn.execute(
                        """
                        INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
                        VALUES ('WORKER', %s, 'SPLIT_BUDGET_EXHAUSTED_MANUAL_REVIEW', 'ORDER', %s, %s, %s)
                        """,
                        (job.lease_owner, snap["out_trade_no"], reason[:500], now_done),
                    )
        else:
            if fail_job_in_tx(conn, job, last_error=reason, now=now_done):
                conn.execute(
                    """
                    UPDATE profit_sharing_intents
                    SET status = 'MANUAL_REVIEW',
                        wx_order_id = COALESCE(NULLIF(%s, ''), wx_order_id),
                        last_error = %s,
                        updated_at = %s
                    WHERE id = %s
                    """,
                    (wx_order_id, translate_wx_split_error(reason)[:500], now_done, snap["intent_id"]),
                )
                conn.execute(
                    """
                    INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
                    VALUES ('WORKER', %s, 'SPLIT_MANUAL_REVIEW_ALERT', 'ORDER', %s, %s, %s)
                    """,
                    (job.lease_owner, snap["out_trade_no"], reason[:500], now_done),
                )

    return {"outcome": outcome, "detail_id": detail_id, "reason": reason}


def _retry_or_escalate_split(
    pg: PgDatabase,
    job: ClaimedJob,
    snap: dict[str, Any],
    action_logs: list[tuple[str, int, str]],
    reason: str,
    clock: Clock,
) -> dict[str, Any]:
    now_err = clock.now_utc()
    exhausted = False
    with pg.transaction("worker") as conn:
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
        ok, exhausted = reschedule_job_in_tx(
            conn,
            job,
            run_after=now_err + timedelta(seconds=_backoff_seconds(job.attempts)),
            last_error=reason,
            now=now_err,
        )
        if ok:
            if exhausted:
                conn.execute(
                    "UPDATE profit_sharing_intents SET status = 'MANUAL_REVIEW', last_error = %s, updated_at = %s WHERE id = %s",
                    (translate_wx_split_error(reason)[:500], now_err, snap["intent_id"]),
                )
                conn.execute(
                    """
                    INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
                    VALUES ('WORKER', %s, 'SPLIT_BUDGET_EXHAUSTED_MANUAL_REVIEW', 'ORDER', %s, %s, %s)
                    """,
                    (job.lease_owner, snap["out_trade_no"], reason[:500], now_err),
                )
            else:
                conn.execute(
                    "UPDATE profit_sharing_intents SET last_error = %s, updated_at = %s WHERE id = %s",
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
    now = clock.now_utc()
    translated = translate_wx_split_error(reason)[:500]
    with pg.transaction("worker") as conn:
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
                now=now,
            )
        if fail_job_in_tx(conn, job, last_error=reason, now=now):
            conn.execute(
                "UPDATE profit_sharing_intents SET status = 'MANUAL_REVIEW', last_error = %s, updated_at = %s WHERE id = %s",
                (translated, now, snap["intent_id"]),
            )
            conn.execute(
                """
                INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
                VALUES ('WORKER', %s, 'SPLIT_MANUAL_REVIEW_ALERT', 'ORDER', %s, %s, %s)
                """,
                (job.lease_owner, snap["out_trade_no"], reason[:500], now),
            )
    return {"outcome": "MANUAL_REVIEW", "reason": reason}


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
) -> dict[str, Any]:
    now = clock.now_utc()
    reason_detail = reason_detail.strip()
    if not reason_detail:
        raise HTTPException(400, "请填写申诉说明")

    with pg.transaction("api") as conn:
        order = conn.execute(
            "SELECT * FROM orders WHERE out_trade_no = %s FOR UPDATE",
            (order_out_trade_no,),
        ).fetchone()
        if order is None:
            raise HTTPException(404, "订单不存在")
        if int(order["buyer_user_id"]) != int(appellant_user_id):
            raise HTTPException(403, "仅订单付款人可发起售后申诉")
        if order["pay_status"] not in ("PAID", "ANOMALY_REVIEW", "REFUNDED"):
            raise HTTPException(400, "当前订单状态暂不支持售后申诉")

        paid_ref = order["paid_at"] or order["created_at"]
        exceeds_365 = (now - paid_ref) > timedelta(days=365)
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
                reason_code.strip()[:40] or "OTHER",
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
    cfg: HopeSettings,
    now: datetime,
) -> None:
    """Fix I07: Only resume PAUSED split when ZERO open appeals AND ZERO in-flight/unknown refunds remain!"""
    intent = conn.execute(
        "SELECT * FROM profit_sharing_intents WHERE order_id = %s FOR UPDATE",
        (order["id"],),
    ).fetchone()
    if not intent or intent["status"] != "PAUSED":
        return
    if _has_open_financial_holds(conn, int(order["id"])):
        return

    committed = _compute_committed_refund_fen(conn, int(order["id"]))
    remaining = int(order["amount_fen"]) - committed
    ratio_cap = (remaining * cfg.merchant_max_split_bps) // 10000
    if remaining <= 0:
        conn.execute(
            "UPDATE profit_sharing_intents SET status = 'CANCELLED', last_error = 'FULL_REFUND_COMPLETED', updated_at = %s WHERE id = %s",
            (now, intent["id"]),
        )
    elif ratio_cap >= FIXED_COMMISSION_FEN:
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


def apply_refund_fact_in_tx(
    conn: Any,
    *,
    refund_id: int,
    source: str,  # 'NOTIFY' | 'QUERY'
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
) -> dict[str, Any]:
    """
    SINGLE shared transactional state machine for BOTH refund webhooks (NOTIFY) AND polling (QUERY)!
    Fixes C01, C02, C03, C04, I07:
    - C01: NOTIFY follows WeChat's official refund-notify schema (no `currency` inside amount; validates against frozen CNY order);
           QUERY requires explicit `currency == 'CNY'`. Notify mismatch keeps UNKNOWN_PENDING_QUERY so polling continues!
    - C02: Re-locks orders -> refunds -> appeals -> intents; NEVER regresses SUCCESS/MANUAL_COMPLETED!
           Unifies job completion + appeal completion + partial-refund split resume!
    - C03: Exact match `wx_refund_fen == requested_fen` required for SUCCESS; short refund enters SHORT_REFUND_REVIEW
           and keeps appeal open (NEVER marks COMPLETED!).
    - I07: Absorbed commission accounted on order upon actual SUCCESS; resumes split only if zero open holds remain.
    """
    ref_meta = conn.execute("SELECT order_id FROM refunds WHERE id = %s", (refund_id,)).fetchone()
    if ref_meta is None:
        if job is not None:
            complete_job_in_tx(conn, job, now=now)
        return {"outcome": "MISSING"}

    # Strict lock order: orders -> refunds -> after_sales_appeals -> profit_sharing_intents -> background_jobs
    order = conn.execute("SELECT * FROM orders WHERE id = %s FOR UPDATE", (ref_meta["order_id"],)).fetchone()
    ref = conn.execute("SELECT * FROM refunds WHERE id = %s FOR UPDATE", (refund_id,)).fetchone()
    assert order is not None and ref is not None

    # Fix C02: Never regress finalized refund!
    if ref["status"] in ("SUCCESS", "MANUAL_COMPLETED"):
        if job is not None:
            complete_job_in_tx(conn, job, now=now)
        return {"outcome": ref["status"], "out_refund_no": ref["out_refund_no"], "idempotent": True}

    norm_status = (wx_status or "PROCESSING").strip().upper()
    dedupe_key = f"refund:{ref['out_refund_no']}"

    if norm_status == "SUCCESS":
        # Contract-specific strict verification (C01)
        mismatches: list[str] = []
        if not wx_out_refund_no or wx_out_refund_no != str(ref["out_refund_no"]):
            mismatches.append(f"OUT_REFUND_NO_MISMATCH:{wx_out_refund_no or 'MISSING'}")
        if order["transaction_id"] and (not wx_tx_id or wx_tx_id != str(order["transaction_id"])):
            mismatches.append(f"TX_MISMATCH:{wx_tx_id or 'MISSING'}")
        if wx_out_trade_no and wx_out_trade_no != str(order["out_trade_no"]):
            mismatches.append(f"OUT_TRADE_NO_MISMATCH:{wx_out_trade_no}")
        if not wx_refund_id:
            mismatches.append("MISSING_WX_REFUND_ID")
        if wx_total_fen is not None and int(wx_total_fen) != int(order["amount_fen"]):
            mismatches.append(f"ORDER_TOTAL_MISMATCH:{wx_total_fen}!={order['amount_fen']}")
        if source == "QUERY":
            if wx_currency != "CNY":
                mismatches.append(f"CURRENCY_MISMATCH:{wx_currency or 'MISSING'}")
        else:
            # NOTIFY: WeChat refund notify amount has no currency field; confirm via frozen CNY order
            if str(order["currency"]).upper() != "CNY" or (wx_currency and wx_currency != "CNY"):
                mismatches.append(f"CURRENCY_MISMATCH:{wx_currency or order['currency']}")
        if wx_refund_fen is None or isinstance(wx_refund_fen, bool) or int(wx_refund_fen) <= 0:
            mismatches.append(f"REFUND_AMOUNT_MISSING_OR_ZERO:{wx_refund_fen}")
        elif int(wx_refund_fen) > int(ref["requested_fen"]):
            mismatches.append(f"REFUND_AMOUNT_EXCEEDS_REQUESTED:{wx_refund_fen}>{ref['requested_fen']}")

        if mismatches:
            reason = ";".join(mismatches)
            conn.execute(
                """
                UPDATE refunds
                SET status = 'UNKNOWN_PENDING_QUERY',
                    last_error = %s,
                    updated_at = %s
                WHERE id = %s
                """,
                (reason[:500], now, ref["id"]),
            )
            conn.execute(
                """
                INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
                VALUES ('SYSTEM', %s, 'REFUND_FACT_MISMATCH_KEEP_POLLING', 'REFUND', %s, %s, %s)
                """,
                (source, ref["out_refund_no"], reason[:500], now),
            )
            if job is not None:
                reschedule_job_in_tx(conn, job, run_after=now + timedelta(seconds=30), last_error=reason, now=now)
            else:
                enqueue_job(
                    conn,
                    job_type="REFUND_EXECUTE",
                    dedupe_key=dedupe_key,
                    payload={"refund_id": int(ref["id"]), "out_refund_no": ref["out_refund_no"]},
                    run_after=now,
                    now=now,
                    reset_if_cancelled=True,
                )
            return {"outcome": "MISMATCH", "reason": reason}

        assert wx_refund_fen is not None
        actual_int = int(wx_refund_fen)
        req_int = int(ref["requested_fen"])

        # Fix C03: Short refund MUST NOT mark SUCCESS or COMPLETED!
        if actual_int < req_int:
            diff = req_int - actual_int
            if job is not None and not fail_job_in_tx(conn, job, last_error=f"SHORT_REFUND:{actual_int}<{req_int}", now=now):
                return {"outcome": "STALE_LEASE"}
            conn.execute(
                """
                UPDATE refunds
                SET status = 'SHORT_REFUND_REVIEW',
                    wx_refund_id = %s,
                    actual_refund_fen = %s,
                    short_refund_diff_fen = %s,
                    last_error = %s,
                    updated_at = %s
                WHERE id = %s
                """,
                (wx_refund_id, actual_int, diff, f"SHORT_REFUND:{actual_int}<{req_int}", now, ref["id"]),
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

        # Exact full match for this refund intent!
        if job is not None:
            if not complete_job_in_tx(conn, job, now=now):
                return {"outcome": "STALE_LEASE"}
        else:
            conn.execute(
                "UPDATE background_jobs SET status = 'SUCCEEDED', lease_until = NULL, updated_at = %s WHERE dedupe_key = %s AND status IN ('PENDING', 'RUNNING')",
                (now, dedupe_key),
            )

        conn.execute(
            """
            UPDATE refunds
            SET status = 'SUCCESS',
                wx_refund_id = %s,
                actual_refund_fen = %s,
                short_refund_diff_fen = 0,
                succeeded_at = COALESCE(succeeded_at, %s),
                last_error = '',
                updated_at = %s
            WHERE id = %s
            """,
            (wx_refund_id, actual_int, now, now, ref["id"]),
        )
        _record_order_absorbed_commission_if_split_succeeded(conn, order, int(ref["id"]), now)

        total_refunded = int(
            conn.execute(
                "SELECT COALESCE(SUM(actual_refund_fen), 0) AS s FROM refunds WHERE order_id = %s AND status IN ('SUCCESS', 'MANUAL_COMPLETED')",
                (order["id"],),
            ).fetchone()["s"]
        )
        if total_refunded >= int(order["amount_fen"]):
            conn.execute("UPDATE orders SET pay_status = 'REFUNDED', updated_at = %s WHERE id = %s", (now, order["id"]))
        if ref["appeal_id"]:
            conn.execute(
                "UPDATE after_sales_appeals SET status = 'COMPLETED', updated_at = %s WHERE id = %s",
                (now, ref["appeal_id"]),
            )
        if cfg is not None:
            _resume_split_after_hold_cleared(conn, order, cfg, now)
        return {"outcome": "SUCCESS", "out_refund_no": ref["out_refund_no"], "actual_refund_fen": actual_int}

    if norm_status == "CLOSED":
        if job is not None and not fail_job_in_tx(conn, job, last_error="WX_REFUND_CLOSED", now=now):
            return {"outcome": "STALE_LEASE"}
        conn.execute(
            "UPDATE refunds SET status = 'CLOSED', wx_refund_id = COALESCE(NULLIF(%s, ''), wx_refund_id), last_error = %s, updated_at = %s WHERE id = %s",
            (wx_refund_id, raw_body[:500], now, ref["id"]),
        )
        return {"outcome": "CLOSED", "out_refund_no": ref["out_refund_no"]}

    if norm_status == "ABNORMAL":
        if job is not None and not fail_job_in_tx(conn, job, last_error="WX_REFUND_ABNORMAL", now=now):
            return {"outcome": "STALE_LEASE"}
        conn.execute(
            "UPDATE refunds SET status = 'ABNORMAL', wx_refund_id = COALESCE(NULLIF(%s, ''), wx_refund_id), last_error = %s, updated_at = %s WHERE id = %s",
            (wx_refund_id, raw_body[:500], now, ref["id"]),
        )
        return {"outcome": "ABNORMAL", "out_refund_no": ref["out_refund_no"]}

    # PROCESSING
    if job is not None:
        ok, exhausted = reschedule_job_in_tx(
            conn,
            job,
            run_after=now + timedelta(seconds=10),
            last_error="REFUND_PROCESSING_POLL",
            now=now,
        )
        if not ok:
            return {"outcome": "STALE_LEASE"}
        next_st = "UNKNOWN_PENDING_QUERY" if exhausted else "PROCESSING"
    else:
        next_st = "PROCESSING"

    conn.execute(
        "UPDATE refunds SET status = %s, wx_refund_id = COALESCE(NULLIF(%s, ''), wx_refund_id), updated_at = %s WHERE id = %s",
        (next_st, wx_refund_id, now, ref["id"]),
    )
    return {"outcome": next_st, "out_refund_no": ref["out_refund_no"]}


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
    resolution_note: str = "",
) -> dict[str, Any]:
    """
    Fixes C04 & I07:
    - Any profit_sharing_intent with request_dispatched=TRUE that is NOT verified terminal SUCCESS
      (including PROCESSING, MANUAL_REVIEW, FAILED) MUST be queried at WeChat before approving refund!
      Unknown external split status blocks approval with 409 (never assumed unsplit / absorbed=0!).
    - Cumulative refund check uses _compute_committed_refund_fen (keeps UNKNOWN/dispatched reservations!).
    - Rejecting one appeal resumes split ONLY if zero other open appeals/holds exist!
    - Absorbed commission is NOT pre-claimed on PENDING refund; it's written on order upon actual SUCCESS!
    """
    now = clock.now_utc()

    need_query_snap: dict[str, Any] | None = None
    with pg.transaction("api") as conn:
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
        assert order is not None and ap is not None

        if intent and intent["status"] == "PENDING" and decision == "APPROVE_REFUND":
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
            and (intent["status"] == "PROCESSING" or (intent["request_dispatched"] and intent["status"] in ("MANUAL_REVIEW", "FAILED")))
        ):
            # Fix C04: Any dispatched split not yet verified SUCCESS/UNFROZEN MUST be queried!
            need_query_snap = {
                "intent_id": int(intent["id"]),
                "order_id": order_id_ref,
                "out_trade_no": str(order["out_trade_no"]),
                "transaction_id": str(intent["transaction_id"]),
                "out_order_no": str(intent["out_order_no"]),
                "receiver_openid": str(intent["receiver_openid"]),
            }

    if need_query_snap is not None:
        try:
            q_res = pay_gw.query_profitsharing(
                transaction_id=need_query_snap["transaction_id"],
                out_order_no=need_query_snap["out_order_no"],
            )
        except WeChatPayError as exc:
            raise HTTPException(409, f"已发起的分账单状态未知（查询异常），禁止按未分账核准退款：{exc}") from exc
        if q_res.http_status == 404 and str(q_res.data.get("code", "")).upper() == "RESOURCE_NOT_EXISTS":
            # Confirmed externally never created on WeChat!
            with pg.transaction("api") as conn:
                conn.execute(
                    "UPDATE profit_sharing_intents SET status = 'PAUSED', request_dispatched = FALSE, last_error = 'VERIFIED_NOT_EXISTS_ON_WX', updated_at = %s WHERE id = %s",
                    (clock.now_utc(), need_query_snap["intent_id"]),
                )
        elif q_res.http_status not in (200, 201):
            raise HTTPException(409, f"已发起的分账单状态未知（HTTP {q_res.http_status}），请核清分账终态后再核准退款")
        else:
            outcome, detail_id, wx_order_id, reason = _verify_receiver_success(
                q_res.data,
                expected_tx_id=need_query_snap["transaction_id"],
                expected_out_order_no=need_query_snap["out_order_no"],
                expected_openid=need_query_snap["receiver_openid"],
                expected_amount=FIXED_COMMISSION_FEN,
            )
            now_q = clock.now_utc()
            if outcome == "SUCCESS":
                with pg.transaction("api") as conn:
                    conn.execute(
                        """
                        UPDATE profit_sharing_intents
                        SET status = 'SUCCESS', wx_order_id = %s, wx_detail_id = %s,
                            unfreeze_executed = TRUE, receiver_success_at = COALESCE(receiver_success_at, %s),
                            updated_at = %s
                        WHERE id = %s
                        """,
                        (wx_order_id, detail_id, now_q, now_q, need_query_snap["intent_id"]),
                    )
            elif outcome == "FAILED":
                # Confirmed externally CLOSED/failed by WeChat!
                with pg.transaction("api") as conn:
                    conn.execute(
                        "UPDATE profit_sharing_intents SET status = 'CANCELLED', request_dispatched = FALSE, last_error = %s, updated_at = %s WHERE id = %s",
                        (f"VERIFIED_WX_CLOSED:{reason}"[:500], now_q, need_query_snap["intent_id"]),
                    )
            else:
                raise HTTPException(409, f"该订单分账仍在途或结果未核清（{outcome}: {reason}），禁止按未出款核准退款")

    now2 = clock.now_utc()
    with pg.transaction("api") as conn:
        order = conn.execute("SELECT * FROM orders WHERE id = %s FOR UPDATE", (order_id_ref,)).fetchone()
        intent = conn.execute(
            "SELECT * FROM profit_sharing_intents WHERE order_id = %s FOR UPDATE",
            (order_id_ref,),
        ).fetchone()
        ap = conn.execute("SELECT * FROM after_sales_appeals WHERE appeal_no = %s FOR UPDATE", (appeal_no,)).fetchone()
        assert order is not None and ap is not None

        existing_ref = conn.execute("SELECT * FROM refunds WHERE appeal_id = %s", (ap["id"],)).fetchone()
        if existing_ref is not None:
            if decision == "APPROVE_REFUND":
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
            # Fix I07: Only resume PAUSED split if NO other open appeals or in-flight refunds remain!
            _resume_split_after_hold_cleared(conn, order, cfg, now2)
            updated_ap = conn.execute("SELECT * FROM after_sales_appeals WHERE id = %s", (ap["id"],)).fetchone()
            return {"appeal": _serialize_appeal(updated_ap), "refund": None, "idempotent": False}

        if decision != "APPROVE_REFUND":
            raise HTTPException(400, "decision 仅支持 APPROVE_REFUND 或 REJECT")

        # Re-check intent AFTER re-acquiring order lock (C04)
        if intent and (intent["status"] == "PROCESSING" or (intent["request_dispatched"] and intent["status"] in ("MANUAL_REVIEW", "FAILED"))):
            raise HTTPException(409, "分账处于在途或未知状态，请先核清分账终态后再核准退款")

        committed_refund_fen = _compute_committed_refund_fen(conn, int(order["id"]))
        max_refundable_fen = int(order["amount_fen"]) - committed_refund_fen
        refund_fen = int(approved_refund_fen if approved_refund_fen is not None else max_refundable_fen)
        if refund_fen <= 0 or refund_fen > max_refundable_fen:
            raise HTTPException(
                400,
                f"核准退款金额无效：本次申请 {refund_fen} 分，超过当前剩余可退额度 {max_refundable_fen} 分（订单总额 {order['amount_fen']} 分，已退/在途/待核 {committed_refund_fen} 分）",
            )

        split_succeeded = bool(intent and intent["status"] == "SUCCESS")
        if intent and intent["status"] in ("PENDING", "PAUSED"):
            if committed_refund_fen + refund_fen >= int(order["amount_fen"]):
                conn.execute(
                    "UPDATE profit_sharing_intents SET status = 'CANCELLED', last_error = 'FULL_REFUND_APPROVED', updated_at = %s WHERE id = %s",
                    (now2, intent["id"]),
                )
                pause_job_by_dedupe_key(
                    conn, dedupe_key=f"split:{order['out_trade_no']}", reason="FULL_REFUND_APPROVED", now=now2
                )
            else:
                remaining_after = int(order["amount_fen"]) - (committed_refund_fen + refund_fen)
                ratio_cap = (remaining_after * cfg.merchant_max_split_bps) // 10000
                if ratio_cap < FIXED_COMMISSION_FEN:
                    conn.execute(
                        "UPDATE profit_sharing_intents SET status = 'MANUAL_REVIEW', last_error = 'PARTIAL_REFUND_CAP_INSUFFICIENT', updated_at = %s WHERE id = %s",
                        (now2, intent["id"]),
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

        # Preview absorbed_commission_fen=300 if split_succeeded and not yet absorbed on order (actual order write happens on SUCCESS!)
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
                preview_absorbed,
                now2,
                now2,
                now2,
            ),
        ).fetchone()
        assert ref_row is not None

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
        return {"appeal": _serialize_appeal(updated_ap), "refund": _serialize_refund(ref_row), "idempotent": False}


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

    with pg.transaction("worker") as conn:
        ref_meta = conn.execute("SELECT order_id FROM refunds WHERE id = %s", (refund_pk,)).fetchone()
        if ref_meta is None:
            complete_job_in_tx(conn, job, now=now)
            return {"outcome": "MISSING"}
        order = conn.execute("SELECT * FROM orders WHERE id = %s FOR UPDATE", (ref_meta["order_id"],)).fetchone()
        ref = conn.execute("SELECT * FROM refunds WHERE id = %s FOR UPDATE", (refund_pk,)).fetchone()
        assert order is not None and ref is not None
        if ref["status"] in ("SUCCESS", "CLOSED", "SHORT_REFUND_REVIEW", "MANUAL_COMPLETED"):
            complete_job_in_tx(conn, job, now=now)
            return {"outcome": ref["status"]}
        already_dispatched = bool(ref["external_dispatched"] or ref["status"] in ("PROCESSING", "UNKNOWN_PENDING_QUERY"))
        snap = {
            "refund_pk": int(ref["id"]),
            "out_refund_no": str(ref["out_refund_no"]),
            "order_id": int(order["id"]),
            "out_trade_no": str(order["out_trade_no"]),
            "transaction_id": str(order["transaction_id"] or ""),
            "total_fen": int(order["amount_fen"]),
            "requested_fen": int(ref["requested_fen"]),
            "already_dispatched": already_dispatched,
        }
        if not already_dispatched:
            conn.execute(
                "UPDATE refunds SET external_dispatched = TRUE, status = 'PROCESSING', updated_at = %s WHERE id = %s",
                (now, ref["id"]),
            )

    try:
        if snap["already_dispatched"]:
            res = pay_gw.query_refund(out_refund_no=snap["out_refund_no"])
        else:
            res = pay_gw.create_refund(
                out_refund_no=snap["out_refund_no"],
                refund_fen=snap["requested_fen"],
                total_fen=snap["total_fen"],
                transaction_id=snap["transaction_id"] or None,
                out_trade_no=snap["out_trade_no"],
            )
    except WeChatPayError as exc:
        now_e = clock.now_utc()
        with pg.transaction("worker") as conn:
            ok, exhausted = reschedule_job_in_tx(
                conn,
                job,
                run_after=now_e + timedelta(seconds=_backoff_seconds(job.attempts)),
                last_error=str(exc)[:500],
                now=now_e,
            )
            if ok and exhausted:
                conn.execute(
                    "UPDATE refunds SET status = 'UNKNOWN_PENDING_QUERY', last_error = %s, updated_at = %s WHERE id = %s AND status NOT IN ('SUCCESS', 'MANUAL_COMPLETED')",
                    (str(exc)[:500], now_e, snap["refund_pk"]),
                )
        return {"outcome": "RETRY", "error": str(exc)}

    now2 = clock.now_utc()
    if res.http_status not in (200, 201):
        with pg.transaction("worker") as conn:
            ok, exhausted = reschedule_job_in_tx(
                conn,
                job,
                run_after=now2 + timedelta(seconds=_backoff_seconds(job.attempts)),
                last_error=res.raw_body[:500],
                now=now2,
            )
            if ok and exhausted:
                conn.execute(
                    "UPDATE refunds SET status = 'UNKNOWN_PENDING_QUERY', last_error = %s, updated_at = %s WHERE id = %s AND status NOT IN ('SUCCESS', 'MANUAL_COMPLETED')",
                    (res.raw_body[:500], now2, snap["refund_pk"]),
                )
        return {"outcome": "RETRY", "http_status": res.http_status}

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
            raw_body=res.raw_body,
            cfg=cfg,
            now=now2,
            job=job,
        )


def handle_refund_notify_resource(
    pg: PgDatabase,
    cfg: HopeSettings,
    clock: Clock,
    *,
    resource: dict[str, Any],
) -> dict[str, Any]:
    """Shared entrypoint for /api/pay/refund-notify using apply_refund_fact_in_tx (C01/C02/C03)."""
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
            wx_refund_id=str(resource.get("refund_id") or "").strip(),
            wx_out_refund_no=out_refund_no,
            wx_tx_id=str(resource.get("transaction_id") or "").strip(),
            wx_out_trade_no=str(resource.get("out_trade_no") or "").strip(),
            wx_currency=str(amt.get("currency") or "").strip().upper(),
            wx_total_fen=amt.get("total"),
            wx_refund_fen=amt.get("refund"),
            raw_body=json.dumps(resource, ensure_ascii=False)[:1000],
            cfg=cfg,
            now=now,
            job=None,
        )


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
        assert order is not None and ref is not None

        if ref["channel"] != "MANUAL_OFFLINE":
            raise HTTPException(400, "仅人工渠道退款单可执行线下结案")
        if ref["status"] in ("MANUAL_COMPLETED", "SUCCESS"):
            if int(ref["actual_refund_fen"] or 0) == int(actual_refund_fen) and ref["manual_voucher"] == voucher:
                return _serialize_refund(ref)
            raise HTTPException(409, "该人工退款单已结案，禁止改写已完成记录")
        # Fix C03: Exact match with approved amount!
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
            conn.execute("UPDATE orders SET pay_status = 'REFUNDED', updated_at = %s WHERE id = %s", (now, order["id"]))
        if ref["appeal_id"]:
            conn.execute(
                "UPDATE after_sales_appeals SET status = 'COMPLETED', updated_at = %s WHERE id = %s",
                (now, ref["appeal_id"]),
            )
        if cfg is not None:
            _resume_split_after_hold_cleared(conn, order, cfg, now)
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
