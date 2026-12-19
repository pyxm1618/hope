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
    Strictly verify receiver detail per Tech §4:
    HTTP 200, top-level state=FINISHED, or unfreeze alone NEVER proves payout!
    Returns (outcome, detail_id, wx_order_id, reason)
    where outcome in {'SUCCESS', 'PROCESSING', 'FAILED', 'MISMATCH'}.
    """
    wx_tx = str(data.get("transaction_id", "")).strip()
    wx_out = str(data.get("out_order_no", "")).strip()
    wx_order_id = str(data.get("order_id", "")).strip()
    state = str(data.get("state", "")).upper()

    if wx_tx and wx_tx != expected_tx_id:
        return "MISMATCH", "", wx_order_id, f"TX_MISMATCH:{wx_tx}"
    if wx_out and wx_out != expected_out_order_no:
        return "MISMATCH", "", wx_order_id, f"OUT_ORDER_NO_MISMATCH:{wx_out}"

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

    rec_amount = int(matched.get("amount", -1))
    rec_result = str(matched.get("result", "")).upper()
    detail_id = str(matched.get("detail_id", "")).strip()
    fail_reason = str(matched.get("fail_reason", "")).strip()

    if rec_amount != expected_amount:
        return "MISMATCH", detail_id, wx_order_id, f"AMOUNT_MISMATCH:{rec_amount}!={expected_amount}"

    if rec_result == "SUCCESS":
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
    Execute a single fixed-300-fen profit sharing job.
    Commit-before-external-call:
    1) Short TX locks order & intent, verifies eligibility & no refund hold, transitions PENDING->PROCESSING.
    2) External calls run with ZERO DB locks held.
    3) Short TX writes back verified terminal/retry state.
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
            return {"outcome": "MISSING"}

        if intent["status"] in ("SUCCESS", "CANCELLED", "UNFROZEN", "MANUAL_REVIEW"):
            complete_job_in_tx(conn, job, now=now)
            return {"outcome": intent["status"]}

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
            conn.execute(
                """
                UPDATE profit_sharing_intents
                SET status = 'MANUAL_REVIEW', last_error = 'ALREADY_UNFROZEN', updated_at = %s
                WHERE id = %s
                """,
                (now, intent["id"]),
            )
            fail_job_in_tx(conn, job, last_error="ALREADY_UNFROZEN", now=now)
            return {"outcome": "MANUAL_REVIEW"}

        # Check commercial rule & ratio cap again before sending
        ratio_cap = (int(order["amount_fen"]) * cfg.merchant_max_split_bps) // 10000
        if (
            intent["rule_version"] != COMMISSION_RULE_VERSION
            or int(intent["amount_fen"]) != FIXED_COMMISSION_FEN
            or ratio_cap < FIXED_COMMISSION_FEN
        ):
            reason = f"CAP_OR_RULE_VIOLATION:ratio_cap={ratio_cap},amount={intent['amount_fen']}"
            conn.execute(
                "UPDATE profit_sharing_intents SET status = 'MANUAL_REVIEW', last_error = %s, updated_at = %s WHERE id = %s",
                (reason, now, intent["id"]),
            )
            fail_job_in_tx(conn, job, last_error=reason, now=now)
            return {"outcome": "MANUAL_REVIEW", "reason": reason}

        # Check no active refund is running on this order
        active_refund = conn.execute(
            "SELECT id FROM refunds WHERE order_id = %s AND status IN ('PENDING', 'PROCESSING', 'SUCCESS', 'MANUAL_COMPLETED') LIMIT 1",
            (order_id,),
        ).fetchone()
        if active_refund is not None:
            conn.execute(
                "UPDATE profit_sharing_intents SET status = 'PAUSED', last_error = 'REFUND_ACTIVE', updated_at = %s WHERE id = %s",
                (now, intent["id"]),
            )
            pause_job_by_dedupe_key(conn, dedupe_key=job.dedupe_key, reason="REFUND_ACTIVE", now=now)
            return {"outcome": "PAUSED_FOR_REFUND"}

        in_flight = intent["status"] == "PROCESSING"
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
            # Never issue a new out_order_no on crash/timeout recovery; query original first!
            res = pay_gw.query_profitsharing(
                transaction_id=snap["transaction_id"],
                out_order_no=snap["out_order_no"],
            )
            action_logs.append(("QUERY", res.http_status, res.raw_body))
            if res.http_status == 404 and str(res.data.get("code", "")).upper() == "RESOURCE_NOT_EXISTS":
                # Original request never reached WeChat; safe to check unsplit amount and send same out_order_no
                amt_res = pay_gw.query_profitsharing_amounts(transaction_id=snap["transaction_id"])
                action_logs.append(("QUERY_AMOUNTS", amt_res.http_status, amt_res.raw_body))
                unsplit = int(amt_res.data.get("unsplit_amount", -1))
                if amt_res.http_status == 200 and unsplit < FIXED_COMMISSION_FEN:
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
            # First time: verify remaining unsplit amount >= 300 before requesting
            amt_res = pay_gw.query_profitsharing_amounts(transaction_id=snap["transaction_id"])
            action_logs.append(("QUERY_AMOUNTS", amt_res.http_status, amt_res.raw_body))
            if amt_res.http_status in (200, 201):
                unsplit = int(amt_res.data.get("unsplit_amount", -1))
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
        now_err = clock.now_utc()
        action_logs.append(("ERROR", exc.status_code, str(exc)))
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
            conn.execute(
                "UPDATE profit_sharing_intents SET last_error = %s, updated_at = %s WHERE id = %s",
                (translate_wx_split_error(str(exc))[:500], now_err, snap["intent_id"]),
            )
            reschedule_job_in_tx(
                conn,
                job,
                run_after=now_err + timedelta(seconds=_backoff_seconds(job.attempts)),
                last_error=str(exc),
                now=now_err,
            )
        return {"outcome": "RETRY", "error": str(exc)}

    # Evaluate HTTP / WeChat response
    now_done = clock.now_utc()
    if res.http_status not in (200, 201):
        code = str(res.data.get("code", "")).upper()
        msg = str(res.data.get("message", "") or res.raw_body)
        if code in RETRYABLE_WX_CODES or res.http_status >= 500 or res.http_status == 429:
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
                conn.execute(
                    "UPDATE profit_sharing_intents SET last_error = %s, updated_at = %s WHERE id = %s",
                    (translate_wx_split_error(f"{code}:{msg}")[:500], now_done, snap["intent_id"]),
                )
                reschedule_job_in_tx(
                    conn,
                    job,
                    run_after=now_done + timedelta(seconds=_backoff_seconds(job.attempts)),
                    last_error=f"{code}:{msg}",
                    now=now_done,
                )
            return {"outcome": "RETRY", "code": code}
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
            if reschedule_job_in_tx(
                conn,
                job,
                run_after=now_done + timedelta(seconds=_backoff_seconds(job.attempts)),
                last_error=reason,
                now=now_done,
            ):
                conn.execute(
                    """
                    UPDATE profit_sharing_intents
                    SET status = 'PROCESSING',
                        wx_order_id = COALESCE(NULLIF(%s, ''), wx_order_id),
                        last_error = %s,
                        updated_at = %s
                    WHERE id = %s
                    """,
                    (wx_order_id, reason[:500], now_done, snap["intent_id"]),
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

        # Pause pending (not yet sent) split while appeal is reviewed using shared order lock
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
    Review appeal using shared order lock with profit sharing:
    - If split is PROCESSING (in-flight), query actual WeChat result FIRST before deciding!
    - If split PENDING/PAUSED: cancel split on full refund (or check remaining cap on partial).
    - If split SUCCESS: NEVER deduct ¥3 from customer refund; record company_absorbed_commission_fen=300!
    - If >365 days since paid_at: open MANUAL_OFFLINE refund record & appeal status MANUAL_CHANNEL_REQUIRED.
    """
    now = clock.now_utc()
    # Check if split is currently in-flight; if so, query WeChat outside lock first
    in_flight_snap: dict[str, Any] | None = None
    with pg.transaction("api") as conn:
        ap = conn.execute(
            """
            SELECT a.*, o.out_trade_no, o.transaction_id, o.amount_fen, o.paid_at, o.pay_status
            FROM after_sales_appeals a
            JOIN orders o ON o.id = a.order_id
            WHERE a.appeal_no = %s
            """,
            (appeal_no,),
        ).fetchone()
        if ap is None:
            raise HTTPException(404, "申诉单不存在")
        intent = conn.execute(
            "SELECT * FROM profit_sharing_intents WHERE order_id = %s",
            (ap["order_id"],),
        ).fetchone()
        if intent and intent["status"] == "PROCESSING":
            in_flight_snap = {
                "intent_id": int(intent["id"]),
                "order_id": int(ap["order_id"]),
                "out_trade_no": str(ap["out_trade_no"]),
                "transaction_id": str(intent["transaction_id"]),
                "out_order_no": str(intent["out_order_no"]),
                "receiver_openid": str(intent["receiver_openid"]),
            }

    if in_flight_snap is not None:
        q_res = pay_gw.query_profitsharing(
            transaction_id=in_flight_snap["transaction_id"],
            out_order_no=in_flight_snap["out_order_no"],
        )
        now_q = clock.now_utc()
        if q_res.http_status in (200, 201):
            outcome, detail_id, wx_order_id, _ = _verify_receiver_success(
                q_res.data,
                expected_tx_id=in_flight_snap["transaction_id"],
                expected_out_order_no=in_flight_snap["out_order_no"],
                expected_openid=in_flight_snap["receiver_openid"],
                expected_amount=FIXED_COMMISSION_FEN,
            )
            with pg.transaction("api") as conn:
                if outcome == "SUCCESS":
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
                elif outcome == "PROCESSING":
                    raise HTTPException(409, "该订单分账正在微信处理中，请稍候查清分账终态后再核准退款")

    with pg.transaction("api") as conn:
        ap = conn.execute(
            "SELECT * FROM after_sales_appeals WHERE appeal_no = %s FOR UPDATE",
            (appeal_no,),
        ).fetchone()
        if ap is None:
            raise HTTPException(404, "申诉单不存在")
        order = conn.execute("SELECT * FROM orders WHERE id = %s FOR UPDATE", (ap["order_id"],)).fetchone()
        assert order is not None
        intent = conn.execute(
            "SELECT * FROM profit_sharing_intents WHERE order_id = %s FOR UPDATE",
            (order["id"],),
        ).fetchone()

        if decision == "REJECT":
            conn.execute(
                """
                UPDATE after_sales_appeals
                SET status = 'REJECTED', reviewer_id = %s, resolution_note = %s, reviewed_at = %s, updated_at = %s
                WHERE id = %s
                """,
                (reviewer_id, resolution_note[:1000], now, now, ap["id"]),
            )
            # Resume paused split if rejected
            if intent and intent["status"] == "PAUSED":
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
                )
            updated_ap = conn.execute("SELECT * FROM after_sales_appeals WHERE id = %s", (ap["id"],)).fetchone()
            return {"appeal": _serialize_appeal(updated_ap), "refund": None}

        if decision != "APPROVE_REFUND":
            raise HTTPException(400, "decision 仅支持 APPROVE_REFUND 或 REJECT")

        refund_fen = int(approved_refund_fen if approved_refund_fen is not None else order["amount_fen"])
        if refund_fen <= 0 or refund_fen > int(order["amount_fen"]):
            raise HTTPException(400, "核准退款金额无效")

        # Never deduct ¥3 from customer refund even if split already succeeded!
        split_succeeded = bool(intent and intent["status"] == "SUCCESS")
        absorbed_commission = FIXED_COMMISSION_FEN if split_succeeded else 0

        if intent and intent["status"] in ("PENDING", "PAUSED"):
            if refund_fen == int(order["amount_fen"]):
                conn.execute(
                    "UPDATE profit_sharing_intents SET status = 'CANCELLED', last_error = 'FULL_REFUND_APPROVED', updated_at = %s WHERE id = %s",
                    (now, intent["id"]),
                )
                pause_job_by_dedupe_key(
                    conn, dedupe_key=f"split:{order['out_trade_no']}", reason="FULL_REFUND_APPROVED", now=now
                )
            else:
                # Partial refund: re-check whether remaining amount still supports 300 fen within cap
                remaining_fen = int(order["amount_fen"]) - refund_fen
                ratio_cap = (remaining_fen * cfg.merchant_max_split_bps) // 10000
                if ratio_cap < FIXED_COMMISSION_FEN:
                    conn.execute(
                        "UPDATE profit_sharing_intents SET status = 'MANUAL_REVIEW', last_error = 'PARTIAL_REFUND_CAP_INSUFFICIENT', updated_at = %s WHERE id = %s",
                        (now, intent["id"]),
                    )

        paid_ref = order["paid_at"] or order["created_at"]
        exceeds_365 = bool(ap["exceeds_365_days"] or (now - paid_ref) > timedelta(days=365))
        seq = int(conn.execute("SELECT COUNT(*) AS c FROM refunds WHERE order_id = %s", (order["id"],)).fetchone()["c"]) + 1
        out_refund_no = f"RF_{order['out_trade_no']}_{seq}"

        if exceeds_365:
            appeal_status = "MANUAL_CHANNEL_REQUIRED"
            refund_channel = "MANUAL_OFFLINE"
            refund_status = "PENDING"
        else:
            appeal_status = "APPROVED_REFUND"
            refund_channel = "WECHAT_API"
            refund_status = "PENDING"

        conn.execute(
            """
            UPDATE after_sales_appeals
            SET status = %s, reviewer_id = %s, resolution_note = %s,
                approved_refund_fen = %s, exceeds_365_days = %s,
                reviewed_at = %s, updated_at = %s
            WHERE id = %s
            """,
            (appeal_status, reviewer_id, resolution_note[:1000], refund_fen, exceeds_365, now, now, ap["id"]),
        )

        ref_row = conn.execute(
            """
            INSERT INTO refunds (
                out_refund_no, order_id, appeal_id, channel, requested_fen,
                split_already_succeeded, company_absorbed_commission_fen,
                status, requested_at, created_at, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
                refund_status,
                now,
                now,
                now,
            ),
        ).fetchone()
        assert ref_row is not None

        if refund_channel == "WECHAT_API":
            enqueue_job(
                conn,
                job_type="REFUND_EXECUTE",
                dedupe_key=f"refund:{out_refund_no}",
                payload={"refund_id": int(ref_row["id"]), "out_refund_no": out_refund_no},
                run_after=now,
                now=now,
                max_attempts=10,
            )

        updated_ap = conn.execute("SELECT * FROM after_sales_appeals WHERE id = %s", (ap["id"],)).fetchone()
        return {"appeal": _serialize_appeal(updated_ap), "refund": _serialize_refund(ref_row)}


def execute_refund_job(
    pg: PgDatabase,
    pay_gw: WeChatPayGateway,
    clock: Clock,
    job: ClaimedJob,
) -> dict[str, Any]:
    """
    Execute/poll WeChat refund until terminal status.
    Acceptance (PROCESSING) != SUCCESS! Keeps polling until SUCCESS / CLOSED / ABNORMAL.
    """
    refund_pk = int(job.payload["refund_id"])
    now = clock.now_utc()

    with pg.transaction("worker") as conn:
        ref = conn.execute("SELECT * FROM refunds WHERE id = %s FOR UPDATE", (refund_pk,)).fetchone()
        if ref is None:
            complete_job_in_tx(conn, job, now=now)
            return {"outcome": "MISSING"}
        if ref["status"] in ("SUCCESS", "CLOSED", "ABNORMAL", "MANUAL_COMPLETED"):
            complete_job_in_tx(conn, job, now=now)
            return {"outcome": ref["status"]}
        order = conn.execute("SELECT * FROM orders WHERE id = %s", (ref["order_id"],)).fetchone()
        assert order is not None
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

    now2 = clock.now_utc()
    if res.http_status not in (200, 201):
        with pg.transaction("worker") as conn:
            reschedule_job_in_tx(
                conn,
                job,
                run_after=now2 + timedelta(seconds=_backoff_seconds(job.attempts)),
                last_error=res.raw_body[:500],
                now=now2,
            )
        return {"outcome": "RETRY", "http_status": res.http_status}

    wx_status = str(res.data.get("status", "PROCESSING")).upper()
    wx_refund_id = str(res.data.get("refund_id", "")).strip()
    amt = res.data.get("amount") if isinstance(res.data.get("amount"), dict) else {}
    actual_refund = amt.get("refund")

    with pg.transaction("worker") as conn:
        if wx_status == "SUCCESS":
            if complete_job_in_tx(conn, job, now=now2):
                actual_int = int(actual_refund) if actual_refund is not None else snap["requested_fen"]
                conn.execute(
                    """
                    UPDATE refunds
                    SET status = 'SUCCESS', wx_refund_id = COALESCE(NULLIF(%s, ''), wx_refund_id),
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
            if reschedule_job_in_tx(
                conn,
                job,
                run_after=now2 + timedelta(seconds=10),
                last_error="REFUND_PROCESSING_POLL",
                now=now2,
            ):
                conn.execute(
                    """
                    UPDATE refunds
                    SET status = 'PROCESSING', wx_refund_id = COALESCE(NULLIF(%s, ''), wx_refund_id),
                        updated_at = %s
                    WHERE id = %s
                    """,
                    (wx_refund_id, now2, snap["refund_pk"]),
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
) -> dict[str, Any]:
    now = clock.now_utc()
    if not manual_voucher.strip():
        raise HTTPException(400, "人工渠道退款必须留存人工凭证号/说明")
    with pg.transaction("api") as conn:
        ref = conn.execute("SELECT * FROM refunds WHERE out_refund_no = %s FOR UPDATE", (out_refund_no,)).fetchone()
        if ref is None:
            raise HTTPException(404, "退款单不存在")
        if ref["channel"] != "MANUAL_OFFLINE":
            raise HTTPException(400, "仅人工渠道退款单可执行线下结案")
        order = conn.execute("SELECT * FROM orders WHERE id = %s FOR UPDATE", (ref["order_id"],)).fetchone()
        assert order is not None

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
            (actual_refund_fen, manual_voucher.strip()[:500], now, now, ref["id"]),
        )
        if actual_refund_fen >= int(order["amount_fen"]):
            conn.execute("UPDATE orders SET pay_status = 'REFUNDED', updated_at = %s WHERE id = %s", (now, order["id"]))
        if ref["appeal_id"]:
            conn.execute(
                "UPDATE after_sales_appeals SET status = 'COMPLETED', updated_at = %s WHERE id = %s",
                (now, ref["appeal_id"]),
            )
        conn.execute(
            """
            INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
            VALUES ('ADMIN', %s, 'MANUAL_REFUND_COMPLETED', 'REFUND', %s, %s, %s)
            """,
            (operator_id, out_refund_no, manual_voucher.strip()[:500], now),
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
