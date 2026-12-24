ALTER TABLE refunds ADD COLUMN closed_manual_authorized_at timestamptz,
 ADD COLUMN overlapping_wx_refund_fen integer CHECK(overlapping_wx_refund_fen>0),
 ADD COLUMN overlapping_wx_seen_at timestamptz;
ALTER TABLE orders ADD COLUMN historical_payment_clock_review boolean NOT NULL DEFAULT FALSE;
-- Preserve delivered service clocks/entitlements: only mark known impossible
-- payment dates for financial reconciliation rather than rewriting history.
UPDATE orders SET historical_payment_clock_review=TRUE,channel_reported_paid_at=paid_at
WHERE channel_payment_verified AND paid_at IS NOT NULL AND first_confirmed_at IS NOT NULL
 AND (paid_at<created_at-interval '60 seconds' OR paid_at>first_confirmed_at+interval '60 seconds')
 AND EXISTS(SELECT 1 FROM experiences e WHERE e.order_id=orders.id);

ALTER TABLE refunds ADD COLUMN overlapping_wx_event_at timestamptz,
 ADD COLUMN overlapping_wx_customer_fen integer CHECK(overlapping_wx_customer_fen BETWEEN 0 AND overlapping_wx_refund_fen);
