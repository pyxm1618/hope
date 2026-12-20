-- Keep the checkout attribution identity distinct from commission eligibility.
-- Existing normal promoted orders retain the identity they already recorded.
-- Old self-purchases have no recoverable exact scan identity; their existing
-- order remains recoverable explicitly, not via an ambiguous checkout retry.
SET LOCAL lock_timeout = '5s';
ALTER TABLE orders
    ADD COLUMN IF NOT EXISTS checkout_promo_entitlement_id BIGINT
    REFERENCES promo_entitlements(id) ON DELETE SET NULL;
UPDATE orders
SET checkout_promo_entitlement_id = promo_entitlement_id
WHERE entry_source = 'DIRECT_SCAN'
  AND checkout_promo_entitlement_id IS NULL AND promo_entitlement_id IS NOT NULL;
