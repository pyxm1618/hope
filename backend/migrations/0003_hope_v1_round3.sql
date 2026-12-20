-- HOPE V1 Round-3 Hardening & Legacy 0001 Upgrade Migration
-- Safe to apply both on fresh schemas and on databases originally initialized with early 0001 (8f0a581).

-- 1) Ensure legacy 0001 columns are upgraded idempotently
ALTER TABLE seats
    ADD COLUMN IF NOT EXISTS buyer_private_memo_encrypted TEXT NOT NULL DEFAULT '';

ALTER TABLE gifted_wishes
    ADD COLUMN IF NOT EXISTS seat_mode TEXT NOT NULL DEFAULT 'GIFT_BY_BUYER';

ALTER TABLE wish_drafts
    ADD COLUMN IF NOT EXISTS seat_mode TEXT NOT NULL DEFAULT 'SELF_WRITE';

ALTER TABLE sealed_wishes
    ADD COLUMN IF NOT EXISTS seat_mode TEXT NOT NULL DEFAULT 'SELF_WRITE';

ALTER TABLE ai_turns
    ADD COLUMN IF NOT EXISTS options_encrypted TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS metadata_encrypted TEXT NOT NULL DEFAULT '';

-- 2) Server-side one-time OAuth state nonce store (prevents OAuth replay / duplicate promo entitlement)
CREATE TABLE IF NOT EXISTS oauth_nonces (
    nonce TEXT PRIMARY KEY,
    entry TEXT NOT NULL,
    promo_code TEXT NOT NULL DEFAULT '',
    user_id BIGINT NULL REFERENCES users(id),
    entitlement_token TEXT NOT NULL DEFAULT '',
    promo_error TEXT NOT NULL DEFAULT '',
    consumed_at TIMESTAMPTZ NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_oauth_nonces_expires ON oauth_nonces (expires_at);

-- 3) Order-level company-absorbed commission tracking (not lost if an earlier refund fails)
ALTER TABLE orders
    ADD COLUMN IF NOT EXISTS absorbed_commission_fen INTEGER NOT NULL DEFAULT 0;

ALTER TABLE orders
    DROP CONSTRAINT IF EXISTS ck_orders_absorbed_commission;
ALTER TABLE orders
    ADD CONSTRAINT ck_orders_absorbed_commission CHECK (absorbed_commission_fen IN (0, 300));

-- 4) External dispatch flags & short-refund / unknown-query states for financial accuracy
ALTER TABLE profit_sharing_intents
    ADD COLUMN IF NOT EXISTS request_dispatched BOOLEAN NOT NULL DEFAULT FALSE;

UPDATE profit_sharing_intents
SET request_dispatched = TRUE
WHERE status IN ('PROCESSING', 'SUCCESS', 'FAILED', 'MANUAL_REVIEW')
  AND request_dispatched = FALSE
  AND first_requested_at IS NOT NULL;

ALTER TABLE refunds
    ADD COLUMN IF NOT EXISTS external_dispatched BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS short_refund_diff_fen INTEGER NOT NULL DEFAULT 0;

UPDATE refunds
SET external_dispatched = TRUE
WHERE status IN ('PROCESSING', 'SUCCESS', 'ABNORMAL')
  AND external_dispatched = FALSE;

ALTER TABLE refunds
    DROP CONSTRAINT IF EXISTS refunds_status_check;
ALTER TABLE refunds
    ADD CONSTRAINT refunds_status_check CHECK (
        status IN (
            'PENDING', 'PROCESSING', 'UNKNOWN_PENDING_QUERY',
            'SHORT_REFUND_REVIEW', 'SUCCESS', 'CLOSED', 'ABNORMAL', 'MANUAL_COMPLETED'
        )
    );

ALTER TABLE refunds
    DROP CONSTRAINT IF EXISTS ck_refunds_success_evidence;
ALTER TABLE refunds
    ADD CONSTRAINT ck_refunds_success_evidence CHECK (
        status NOT IN ('SUCCESS', 'MANUAL_COMPLETED')
        OR (actual_refund_fen IS NOT NULL AND actual_refund_fen = requested_fen AND succeeded_at IS NOT NULL)
    );

-- Replace unconditional absorbed index so only finalized refunds claim the absorbed flag
DROP INDEX IF EXISTS uq_refunds_single_absorbed_commission;
CREATE UNIQUE INDEX IF NOT EXISTS uq_refunds_single_absorbed_commission
    ON refunds (order_id)
    WHERE company_absorbed_commission_fen > 0 AND status IN ('SUCCESS', 'MANUAL_COMPLETED');

-- 5) SMS stable client correlation ref for crash recovery without resending
ALTER TABLE sms_subscriptions
    ADD COLUMN IF NOT EXISTS client_msg_ref TEXT NOT NULL DEFAULT '';
