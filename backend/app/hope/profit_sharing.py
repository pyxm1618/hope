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
    """
    Fixes B04: Strictly requires NON-EMPTY matching transaction_id AND out_order_no,
    plus exact PERSONAL_OPENID receiver detail matching account, amount=300, result=SUCCESS.
    """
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


def execute_profit_share_job(
    pg: PgDatabase,
    pay_gw: WeChatPayGateway,
    cfg: HopeSettings,
    clock: Clock,
    job: ClaimedJob,
) -> dict[str, Any]:
    """
    Global lock order: orders -> profit_sharing_intents -> refunds -> background_jobs.
    Fixes B03, B04, I04, I06:
    - If intent is ALREADY PROCESSING (in-flight), ALWAYS allow querying WeChat even if a refund exists!
    - Only pause NEW (PENDING) split requests when an in-flight refund (PENDING/PROCESSING) exists.
    - For completed partial refunds, check remaining net amount against 300 fen cap before proceeding.
    - If query_profitsharing_amounts returns non-200 or missing unsplit_amount -> DO NOT request split!
    - All business state writes are gated on job lease CAS (*_in_tx).
    """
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

        in_flight = intent["status"] == "PROCESSING"

        # If NOT yet sent to WeChat, check pause / order status / eligible_at / in-flight refunds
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

            # Distinguish IN-FLIGHT refunds (pause new split) vs COMPLETED partial refunds (re-check cap!)
            inflight_refund = conn.execute(
                "SELECT id FROM refunds WHERE order_id = %s AND status IN ('PENDING', 'PROCESSING') LIMIT 1",
                (order_id,),
            ).fetchone()
            if inflight_refund is not None:
                conn.execute(
                    "UPDATE profit_sharing_intents SET status = 'PAUSED', last_error = 'REFUND_IN_FLIGHT', updated_at = %s WHERE id = %s",
                    (now, intent["id"]),
                )
                pause_job_by_dedupe_key(conn, dedupe_key=job.dedupe_key, reason="REFUND_IN_FLIGHT", now=now)
                return {"outcome": "PAUSED_FOR_REFUND"}

            completed_refunded = int(
                conn.execute(
                    "SELECT COALESCE(SUM(actual_refund_fen), 0) AS s FROM refunds WHERE order_id = %s AND status IN ('SUCCESS', 'MANUAL_COMPLETED')",
                    (order_id,),
                ).fetchone()["s"]
            )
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
                    attempts = attempts + 1,
                    first_requested_at = COALESCE(first_requested_at, %s),
                    updated_at = %s
                WHERE id = %s
                """,
                (now, now, intent["id"]),
            )

    # ---- EXTERNAL CALLS OUTSIDE DB LOCK ----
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
                # Fix B03: Non-200 or missing unsplit_amount MUST NOT proceed to request split!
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
            # Fix B03: Unknown remaining amount MUST NOT send new split request!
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


# ---------------- After-Sales Appeals & Refunds ----------------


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
        # Lock order FIRST -> profit_sharing_intents -> insert appeal (strict lock order!)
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
    Fixes B02, B03, B06, I06:
    - Global lock order: orders -> profit_sharing_intents -> after_sales_appeals -> refunds!
    - First freezes PENDING split -> PAUSED; if PROCESSING, queries WeChat outside lock and
      REQUIRES verified terminal status (unknown / non-200 / MISMATCH blocks approval with 409!).
    - After re-acquiring order lock, RE-CHECKS intent.status != 'PROCESSING'!
    - Idempotent single refund per appeal (uq_refunds_single_per_appeal) + cumulative refund cap!
    - Absorbed ¥300 commission recorded AT MOST ONCE per order!
    """
    now = clock.now_utc()

    # Step 1: Resolve order_id, pause any PENDING split, detect any PROCESSING split
    in_flight_snap: dict[str, Any] | None = None
    with pg.transaction("api") as conn:
        ap_meta = conn.execute("SELECT id, order_id FROM after_sales_appeals WHERE appeal_no = %s", (appeal_no,)).fetchone()
        if ap_meta is None:
            raise HTTPException(404, "申诉单不存在")
        order_id_ref = int(ap_meta["order_id"])

        # Strict lock order: orders -> profit_sharing_intents -> after_sales_appeals
        order = conn.execute("SELECT * FROM orders WHERE id = %s FOR UPDATE", (order_id_ref,)).fetchone()
        intent = conn.execute(
            "SELECT * FROM profit_sharing_intents WHERE order_id = %s FOR UPDATE",
            (order_id_ref,),
        ).fetchone()
        ap = conn.execute("SELECT * FROM after_sales_appeals WHERE id = %s FOR UPDATE", (ap_meta["id"],)).fetchone()
        assert order is not None and ap is not None

        # Freeze PENDING split before deciding so worker cannot race it into PROCESSING
        if intent and intent["status"] == "PENDING" and decision == "APPROVE_REFUND":
            conn.execute(
                "UPDATE profit_sharing_intents SET status = 'PAUSED', last_error = %s, updated_at = %s WHERE id = %s",
                (f"REVIEW_FREEZE:{appeal_no}", now, intent["id"]),
            )
            pause_job_by_dedupe_key(
                conn, dedupe_key=f"split:{order['out_trade_no']}", reason=f"REVIEW_FREEZE:{appeal_no}", now=now
            )
        elif intent and intent["status"] == "PROCESSING":
            in_flight_snap = {
                "intent_id": int(intent["id"]),
                "order_id": order_id_ref,
                "out_trade_no": str(order["out_trade_no"]),
                "transaction_id": str(intent["transaction_id"]),
                "out_order_no": str(intent["out_order_no"]),
                "receiver_openid": str(intent["receiver_openid"]),
            }

    # Step 2: If split was in-flight, query WeChat OUTSIDE DB lock (Fix B03: unknown/non-200 blocks approval!)
    if in_flight_snap is not None:
        try:
            q_res = pay_gw.query_profitsharing(
                transaction_id=in_flight_snap["transaction_id"],
                out_order_no=in_flight_snap["out_order_no"],
            )
        except WeChatPayError as exc:
            raise HTTPException(409, f"在途分账查询失败，无法确认佣金是否已出款，请稍后重试：{exc}") from exc
        if q_res.http_status not in (200, 201):
            raise HTTPException(409, f"在途分账状态未知（HTTP {q_res.http_status}），禁止作为未分账核准退款")

        outcome, detail_id, wx_order_id, reason = _verify_receiver_success(
            q_res.data,
            expected_tx_id=in_flight_snap["transaction_id"],
            expected_out_order_no=in_flight_snap["out_order_no"],
            expected_openid=in_flight_snap["receiver_openid"],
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
                    (wx_order_id, detail_id, now_q, now_q, in_flight_snap["intent_id"]),
                )
        elif outcome == "FAILED":
            with pg.transaction("api") as conn:
                conn.execute(
                    "UPDATE profit_sharing_intents SET status = 'FAILED', last_error = %s, updated_at = %s WHERE id = %s",
                    (reason[:500], now_q, in_flight_snap["intent_id"]),
                )
        else:
            raise HTTPException(409, f"该订单分账仍在途或结果未核清（{outcome}: {reason}），请查清分账终态后再核准退款")

    # Step 3: Final atomic decision under strict lock order (orders -> profit_sharing_intents -> after_sales_appeals)
    now2 = clock.now_utc()
    with pg.transaction("api") as conn:
        order = conn.execute("SELECT * FROM orders WHERE id = %s FOR UPDATE", (order_id_ref,)).fetchone()
        intent = conn.execute(
            "SELECT * FROM profit_sharing_intents WHERE order_id = %s FOR UPDATE",
            (order_id_ref,),
        ).fetchone()
        ap = conn.execute("SELECT * FROM after_sales_appeals WHERE appeal_no = %s FOR UPDATE", (appeal_no,)).fetchone()
        assert order is not None and ap is not None

        # Fix B02: Check if this appeal was ALREADY decided (idempotent return if already approved!)
        existing_ref = conn.execute("SELECT * FROM refunds WHERE appeal_id = %s", (ap["id"],)).fetchone()
        if existing_ref is not None:
            if decision == "APPROVE_REFUND":
                return {"appeal": _serialize_appeal(ap), "refund": _serialize_refund(existing_ref), "idempotent": True}
            raise HTTPException(409, "该申诉已生成退款单，不可改为驳回")
        if ap["status"] not in ("SUBMITTED", "UNDER_REVIEW"):
            raise HTTPException(409, f"该申诉已处理完成（当前状态：{ap['status']}），不可重复审核")

        # Fix B03: Re-check intent status AFTER re-acquiring order lock!
        if intent and intent["status"] == "PROCESSING":
            raise HTTPException(409, "分账刚刚进入在途状态，请重新查清分账终态后再审核")

        if decision == "REJECT":
            conn.execute(
                """
                UPDATE after_sales_appeals
                SET status = 'REJECTED', reviewer_id = %s, resolution_note = %s, reviewed_at = %s, updated_at = %s
                WHERE id = %s
                """,
                (reviewer_id, resolution_note[:1000], now2, now2, ap["id"]),
            )
            if intent and intent["status"] == "PAUSED":
                conn.execute(
                    "UPDATE profit_sharing_intents SET status = 'PENDING', last_error = '', updated_at = %s WHERE id = %s",
                    (now2, intent["id"]),
                )
                enqueue_job(
                    conn,
                    job_type="PROFIT_SHARE",
                    dedupe_key=f"split:{order['out_trade_no']}",
                    payload={"order_id": int(order["id"]), "out_trade_no": order["out_trade_no"]},
                    run_after=max(now2, intent["eligible_at"]),
                    now=now2,
                    reset_if_cancelled=True,
                    extend_attempts_on_resume=5,
                )
            updated_ap = conn.execute("SELECT * FROM after_sales_appeals WHERE id = %s", (ap["id"],)).fetchone()
            return {"appeal": _serialize_appeal(updated_ap), "refund": None, "idempotent": False}

        if decision != "APPROVE_REFUND":
            raise HTTPException(400, "decision 仅支持 APPROVE_REFUND 或 REJECT")

        # Fix B02: Cumulative refund check (completed + in-flight pending/processing)
        committed_refund_fen = int(
            conn.execute(
                """
                SELECT COALESCE(SUM(
                    CASE WHEN status IN ('SUCCESS', 'MANUAL_COMPLETED') THEN COALESCE(actual_refund_fen, requested_fen)
                         WHEN status IN ('PENDING', 'PROCESSING') THEN requested_fen
                         ELSE 0 END
                ), 0) AS s
                FROM refunds
                WHERE order_id = %s
                """,
                (order["id"],),
            ).fetchone()["s"]
        )
        max_refundable_fen = int(order["amount_fen"]) - committed_refund_fen
        refund_fen = int(approved_refund_fen if approved_refund_fen is not None else max_refundable_fen)
        if refund_fen <= 0 or refund_fen > max_refundable_fen:
            raise HTTPException(
                400,
                f"核准退款金额无效：本次申请 {refund_fen} 分，超过当前剩余可退额度 {max_refundable_fen} 分（订单总额 {order['amount_fen']} 分，已退/在途 {committed_refund_fen} 分）",
            )

        # Fix I06: Record company-absorbed ¥3 commission AT MOST ONCE per order!
        split_succeeded = bool(intent and intent["status"] == "SUCCESS")
        already_absorbed = (
            conn.execute(
                "SELECT 1 FROM refunds WHERE order_id = %s AND company_absorbed_commission_fen > 0 LIMIT 1",
                (order["id"],),
            ).fetchone()
            is not None
        )
        absorbed_commission = FIXED_COMMISSION_FEN if (split_succeeded and not already_absorbed) else 0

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
        # Deterministic unique out_refund_no bound to appeal_id!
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
                absorbed_commission,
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


def _resume_split_after_partial_refund_if_eligible(
    conn: Any,
    order: dict[str, Any],
    cfg: HopeSettings,
    now: datetime,
) -> None:
    """Fix I06: After a partial refund succeeds, re-verify remaining cap and resume PAUSED split (or escalate)."""
    intent = conn.execute(
        "SELECT * FROM profit_sharing_intents WHERE order_id = %s FOR UPDATE",
        (order["id"],),
    ).fetchone()
    if not intent or intent["status"] != "PAUSED":
        return
    inflight = conn.execute(
        "SELECT 1 FROM refunds WHERE order_id = %s AND status IN ('PENDING', 'PROCESSING') LIMIT 1",
        (order["id"],),
    ).fetchone()
    if inflight is not None:
        return
    total_refunded = int(
        conn.execute(
            "SELECT COALESCE(SUM(actual_refund_fen), 0) AS s FROM refunds WHERE order_id = %s AND status IN ('SUCCESS', 'MANUAL_COMPLETED')",
            (order["id"],),
        ).fetchone()["s"]
    )
    remaining = int(order["amount_fen"]) - total_refunded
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


def execute_refund_job(
    pg: PgDatabase,
    pay_gw: WeChatPayGateway,
    clock: Clock,
    job: ClaimedJob,
    *,
    cfg: HopeSettings | None = None,
) -> dict[str, Any]:
    """
    Fixes B04, B06, I04, I06:
    - Strict lock order: orders -> refunds -> after_sales_appeals -> profit_sharing_intents!
    - Requires verified out_refund_no, transaction_id, currency='CNY', and explicit positive integer amount.refund!
      NEVER substitutes local requested_fen when external amount is missing!
    - Resumes eligible PAUSED split after partial refund completes!
    """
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
        if ref["status"] in ("SUCCESS", "CLOSED", "ABNORMAL", "MANUAL_COMPLETED"):
            complete_job_in_tx(conn, job, now=now)
            return {"outcome": ref["status"]}
        snap = {
            "refund_pk": int(ref["id"]),
            "out_refund_no": str(ref["out_refund_no"]),
            "order_id": int(order["id"]),
            "out_trade_no": str(order["out_trade_no"]),
            "transaction_id": str(order["transaction_id"] or ""),
            "total_fen": int(order["amount_fen"]),
            "requested_fen": int(ref["requested_fen"]),
            "appeal_id": ref["appeal_id"],
            "already_submitted": ref["status"] == "PROCESSING",
        }

    # External WeChat call OUTSIDE DB lock
    try:
        if snap["already_submitted"]:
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
                conn.execute("UPDATE refunds SET status = 'ABNORMAL', last_error = %s, updated_at = %s WHERE id = %s", (str(exc)[:500], now_e, snap["refund_pk"]))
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
                conn.execute("UPDATE refunds SET status = 'ABNORMAL', last_error = %s, updated_at = %s WHERE id = %s", (res.raw_body[:500], now2, snap["refund_pk"]))
        return {"outcome": "RETRY", "http_status": res.http_status}

    wx_status = str(res.data.get("status") or "PROCESSING").upper()
    wx_refund_id = str(res.data.get("refund_id") or "").strip()
    wx_out_ref = str(res.data.get("out_refund_no") or "").strip()
    wx_tx_id = str(res.data.get("transaction_id") or "").strip()
    amt = res.data.get("amount") if isinstance(res.data.get("amount"), dict) else {}
    wx_currency = str(amt.get("currency") or "").strip().upper()
    actual_refund = amt.get("refund")

    # Fix B04: strict evidence verification before accepting SUCCESS!
    mismatch_reason = ""
    if wx_status == "SUCCESS":
        if not wx_out_ref or wx_out_ref != snap["out_refund_no"]:
            mismatch_reason = f"OUT_REFUND_NO_MISMATCH:{wx_out_ref or 'MISSING'}"
        elif snap["transaction_id"] and (not wx_tx_id or wx_tx_id != snap["transaction_id"]):
            mismatch_reason = f"TX_MISMATCH:{wx_tx_id or 'MISSING'}"
        elif wx_currency != "CNY":
            mismatch_reason = f"CURRENCY_MISMATCH:{wx_currency or 'MISSING'}"
        elif actual_refund is None or isinstance(actual_refund, bool) or int(actual_refund) <= 0 or int(actual_refund) > snap["requested_fen"]:
            mismatch_reason = f"REFUND_AMOUNT_INVALID:{actual_refund}"
        elif not wx_refund_id:
            mismatch_reason = "MISSING_WX_REFUND_ID"

    with pg.transaction("worker") as conn:
        # Strict lock order: orders -> refunds -> after_sales_appeals -> profit_sharing_intents
        order = conn.execute("SELECT * FROM orders WHERE id = %s FOR UPDATE", (snap["order_id"],)).fetchone()
        assert order is not None

        if mismatch_reason:
            if fail_job_in_tx(conn, job, last_error=mismatch_reason, now=now2):
                conn.execute(
                    "UPDATE refunds SET status = 'ABNORMAL', last_error = %s, updated_at = %s WHERE id = %s",
                    (mismatch_reason, now2, snap["refund_pk"]),
                )
            return {"outcome": "MISMATCH", "reason": mismatch_reason}

        if wx_status == "SUCCESS":
            if complete_job_in_tx(conn, job, now=now2):
                actual_int = int(actual_refund)
                conn.execute(
                    """
                    UPDATE refunds
                    SET status = 'SUCCESS', wx_refund_id = %s,
                        actual_refund_fen = %s, succeeded_at = COALESCE(succeeded_at, %s),
                        last_error = '', updated_at = %s
                    WHERE id = %s
                    """,
                    (wx_refund_id, actual_int, now2, now2, snap["refund_pk"]),
                )
                total_refunded = int(
                    conn.execute(
                        "SELECT COALESCE(SUM(actual_refund_fen), 0) AS s FROM refunds WHERE order_id = %s AND status IN ('SUCCESS', 'MANUAL_COMPLETED')",
                        (snap["order_id"],),
                    ).fetchone()["s"]
                )
                if total_refunded >= snap["total_fen"]:
                    conn.execute("UPDATE orders SET pay_status = 'REFUNDED', updated_at = %s WHERE id = %s", (now2, snap["order_id"]))
                if snap["appeal_id"]:
                    conn.execute(
                        "UPDATE after_sales_appeals SET status = 'COMPLETED', updated_at = %s WHERE id = %s",
                        (now2, snap["appeal_id"]),
                    )
                if cfg is not None:
                    _resume_split_after_partial_refund_if_eligible(conn, order, cfg, now2)
        elif wx_status in ("CLOSED", "ABNORMAL"):
            if fail_job_in_tx(conn, job, last_error=f"WX_REFUND_{wx_status}", now=now2):
                conn.execute(
                    """
                    UPDATE refunds
                    SET status = %s, wx_refund_id = COALESCE(NULLIF(%s, ''), wx_refund_id),
                        last_error = %s, updated_at = %s
                    WHERE id = %s
                    """,
                    (wx_status, wx_refund_id, res.raw_body[:500], now2, snap["refund_pk"]),
                )
        else:
            ok, exhausted = reschedule_job_in_tx(
                conn,
                job,
                run_after=now2 + timedelta(seconds=10),
                last_error="REFUND_PROCESSING_POLL",
                now=now2,
            )
            if ok:
                next_st = "ABNORMAL" if exhausted else "PROCESSING"
                conn.execute(
                    """
                    UPDATE refunds
                    SET status = %s, wx_refund_id = COALESCE(NULLIF(%s, ''), wx_refund_id),
                        updated_at = %s
                    WHERE id = %s
                    """,
                    (next_st, wx_refund_id, now2, snap["refund_pk"]),
                )

    return {"outcome": wx_status, "out_refund_no": snap["out_refund_no"]}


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
    """Fix B02 & B06: lock order first, reject overwriting terminal record, verify approved & cumulative amount!"""
    now = clock.now_utc()
    voucher = manual_voucher.strip()[:500]
    if not voucher:
        raise HTTPException(400, "人工渠道退款必须留存人工凭证号/说明")

    with pg.transaction("api") as conn:
        ref_meta = conn.execute("SELECT id, order_id FROM refunds WHERE out_refund_no = %s", (out_refund_no,)).fetchone()
        if ref_meta is None:
            raise HTTPException(404, "退款单不存在")

        # Strict lock order: orders -> refunds -> after_sales_appeals -> profit_sharing_intents
        order = conn.execute("SELECT * FROM orders WHERE id = %s FOR UPDATE", (ref_meta["order_id"],)).fetchone()
        ref = conn.execute("SELECT * FROM refunds WHERE id = %s FOR UPDATE", (ref_meta["id"],)).fetchone()
        assert order is not None and ref is not None

        if ref["channel"] != "MANUAL_OFFLINE":
            raise HTTPException(400, "仅人工渠道退款单可执行线下结案")
        if ref["status"] in ("MANUAL_COMPLETED", "SUCCESS"):
            if int(ref["actual_refund_fen"] or 0) == int(actual_refund_fen) and ref["manual_voucher"] == voucher:
                return _serialize_refund(ref)
            raise HTTPException(409, "该人工退款单已结案，禁止改写已完成记录")
        if int(actual_refund_fen) <= 0 or int(actual_refund_fen) > int(ref["requested_fen"]):
            raise HTTPException(400, f"实际人工退款金额须在 1 至核准金额 {ref['requested_fen']} 分之间")

        prior_completed = int(
            conn.execute(
                "SELECT COALESCE(SUM(actual_refund_fen), 0) AS s FROM refunds WHERE order_id = %s AND id <> %s AND status IN ('SUCCESS', 'MANUAL_COMPLETED')",
                (order["id"], ref["id"]),
            ).fetchone()["s"]
        )
        if prior_completed + int(actual_refund_fen) > int(order["amount_fen"]):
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
        if prior_completed + int(actual_refund_fen) >= int(order["amount_fen"]):
            conn.execute("UPDATE orders SET pay_status = 'REFUNDED', updated_at = %s WHERE id = %s", (now, order["id"]))
        if ref["appeal_id"]:
            conn.execute(
                "UPDATE after_sales_appeals SET status = 'COMPLETED', updated_at = %s WHERE id = %s",
                (now, ref["appeal_id"]),
            )
        if cfg is not None:
            _resume_split_after_partial_refund_if_eligible(conn, order, cfg, now)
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
