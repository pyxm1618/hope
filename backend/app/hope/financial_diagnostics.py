"""Allowlisted financial diagnostics. Never retain raw provider/exception strings."""
import json

REASONS = frozenset("""
    ALREADY_UNFROZEN OPEN_APPEAL_OR_REFUND_HOLD NOT_YET_ELIGIBLE PROCESSING
    TX_MISMATCH OUT_ORDER_NO_MISMATCH MISSING_RECEIVERS_ARRAY PROCESSING_NO_DETAIL_YET
    RECEIVER_DETAIL_NOT_FOUND_OR_UNFREEZE_ONLY MISSING_RECEIVER_AMOUNT AMOUNT_MISMATCH
    MISSING_RECEIVER_DETAIL_ID RECEIVER_PENDING RECEIVER_CLOSED UNKNOWN_RECEIVER_RESULT
    UNSPLIT_AMOUNT_UNKNOWN INSUFFICIENT_UNSPLIT_AMOUNT PARTIAL_REFUND_REMAINING_BELOW_CAP
    FULL_REFUND_COMPLETED FULL_REFUND_APPROVED PARTIAL_REFUND_CAP_INSUFFICIENT SHORT_REFUND
    APPEAL_PAUSED WX_REFUND_ABNORMAL WX_REFUND_CLOSED SLOW_RECONCILIATION_EXHAUSTED_MANUAL_CHECK_REQUIRED
    ORDER_CLOSE_NEEDS_REVIEW CLOSE_RETRY NOT_YET_EXPIRED
    LEASE_EXPIRED_MAX_ATTEMPTS_EXHAUSTED PROVIDER_ERROR WORKER_JOB_ERROR
    SYSTEM_ERROR RESOURCE_NOT_EXISTS INVALID_REQUEST PARAM_ERROR NO_AUTH FREQUENCY_LIMITED
    ACCOUNT_ABNORMAL FINISHED SUCCESS CLOSED PENDING FAILED REFUND_NOT_EXIST
""".split())


def safe_financial_reason(value: str) -> str:
    if not value:
        return ""
    head, _, _ = str(value).partition(":")
    return head if head in REASONS else "PROVIDER_ERROR"


def split_log_json(raw: str) -> str:
    try:
        value = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        value = {}
    if not isinstance(value, dict):
        value = {}
    safe = {}
    for k in ("code", "state"):
        if isinstance(value.get(k), str) and value[k] in REASONS:
            safe[k] = value[k]
    amt = value.get("unsplit_amount")
    if type(amt) is int and 0 <= amt <= 10**12:
        safe["unsplit_amount"] = amt
    return json.dumps(safe, separators=(",", ":"))
