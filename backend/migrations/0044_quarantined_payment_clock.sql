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
