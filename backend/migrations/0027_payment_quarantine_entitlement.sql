-- Retain the frozen promotion snapshot on money received after the original
-- order was closed, without reacquiring an entitlement already released.
ALTER TABLE orders
    ADD COLUMN promo_entitlement_detached BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN channel_payment_verified BOOLEAN NOT NULL DEFAULT FALSE,
    ADD CONSTRAINT ck_orders_verified_channel_payment CHECK (
        NOT channel_payment_verified OR (
            NULLIF(transaction_id, '') IS NOT NULL AND paid_at IS NOT NULL AND first_confirmed_at IS NOT NULL
        )
    ),
    ADD CONSTRAINT ck_orders_detached_promo_quarantine CHECK (
        NOT promo_entitlement_detached OR (
            promo_entitlement_id IS NOT NULL AND pay_status IN ('ANOMALY_REVIEW', 'REFUNDED')
        )
    );

DROP INDEX uq_orders_active_entitlement;
CREATE UNIQUE INDEX uq_orders_active_entitlement ON orders (promo_entitlement_id)
    WHERE promo_entitlement_id IS NOT NULL AND NOT promo_entitlement_detached
          AND pay_status IN ('UNPAID', 'PAID', 'REFUNDED', 'ANOMALY_REVIEW');
