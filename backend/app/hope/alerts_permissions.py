"""Minimum grants for the standalone local scan in bill_jobs (not the bill reconciler)."""

ALERT_SCAN_COLUMNS = {
    "background_jobs":{"SELECT":("job_type","dedupe_key","status")},
    "orders": {"SELECT": ("id", "out_trade_no", "pay_status", "first_confirmed_at", "amount_fen",
                           "payment_mchid", "payment_appid")},
    "experiences": {"SELECT": ("id", "order_id")},
    "after_sales_appeals": {"SELECT": ("order_id", "reason_code", "status")},
    "profit_sharing_intents": {"SELECT": ("order_id", "status", "unfreeze_executed",
                                          "receiver_success_at", "eligible_at", "unfreeze_channel_closed_at")},
    "refunds": {"SELECT": ("order_id", "status", "actual_refund_fen", "attribution_verified_at",
                           "succeeded_at", "requested_at")},
    "sms_subscriptions": {"SELECT": ("experience_id", "status")},
    "hope_watch_scans": {"SELECT": ("mchid", "appid", "last_scan_at"),
                         "INSERT": ("mchid", "appid"), "UPDATE": ("last_scan_at",)},
    "hope_financial_watch": {
        "SELECT": ("mchid", "appid", "signal", "event_key", "present", "last_seen_at", "reviewed_at",
                   "occurrences", "local_state", "updated_at"),
        "INSERT": ("mchid", "appid", "signal", "event_key", "order_ref", "local_state",
                   "first_seen_at", "last_seen_at", "updated_at"),
        "UPDATE": ("local_state", "present", "last_seen_at", "updated_at", "resolved_at", "reviewed_at", "occurrences"),
    },
}
ALERT_SEQUENCE = "hope_financial_watch_id_seq"
