-- Only a quarantined receipt can carry a verified cash identity without a
-- trusted date. Preserve the original provider time, never bucket revenue by it.
ALTER TABLE orders ADD COLUMN channel_reported_paid_at TIMESTAMPTZ;
ALTER TABLE orders DROP CONSTRAINT ck_orders_verified_channel_payment;
ALTER TABLE orders ADD CONSTRAINT ck_orders_verified_channel_payment CHECK (
    NOT channel_payment_verified OR (
        NULLIF(transaction_id,'') IS NOT NULL AND first_confirmed_at IS NOT NULL
        AND (paid_at IS NOT NULL OR
             (pay_status='ANOMALY_REVIEW' AND channel_reported_paid_at IS NOT NULL))
    )
);

-- Only quarantine date evidence on undelivered quarantined orders with a
-- provably impossible timestamp. The original authenticated receipt survives.
UPDATE orders SET channel_reported_paid_at=paid_at,paid_at=NULL
WHERE pay_status='ANOMALY_REVIEW' AND channel_payment_verified
  AND write_deadline_at IS NULL AND paid_at IS NOT NULL AND first_confirmed_at IS NOT NULL
  AND (paid_at < created_at-interval '60 seconds' OR paid_at>first_confirmed_at+interval '60 seconds')
  AND NOT EXISTS (SELECT 1 FROM experiences e WHERE e.order_id=orders.id);
