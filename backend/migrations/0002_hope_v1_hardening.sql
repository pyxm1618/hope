-- HOPE V1 Incremental Hardening Migration (upgrades fresh & existing 0001 databases cleanly)

-- 1) Ensure single refund per appeal (prevents duplicate refund creation from same appeal)
CREATE UNIQUE INDEX IF NOT EXISTS uq_refunds_single_per_appeal
    ON refunds (appeal_id)
    WHERE appeal_id IS NOT NULL;

-- 2) Composite owner/experience integrity for free_blessings -> sealed_wishes
ALTER TABLE sealed_wishes
    DROP CONSTRAINT IF EXISTS uq_sealed_wishes_id_exp_owner;
ALTER TABLE sealed_wishes
    ADD CONSTRAINT uq_sealed_wishes_id_exp_owner UNIQUE (id, experience_id, owner_user_id);

ALTER TABLE free_blessings
    DROP CONSTRAINT IF EXISTS fk_free_blessings_sealed_owner;
ALTER TABLE free_blessings
    ADD CONSTRAINT fk_free_blessings_sealed_owner
    FOREIGN KEY (sealed_wish_id, experience_id, recipient_user_id)
    REFERENCES sealed_wishes (id, experience_id, owner_user_id);

-- 3) Enforce wish_drafts.owner_user_id and sealed_wishes.owner_user_id match seat's holder_user_id
CREATE OR REPLACE FUNCTION fn_enforce_seat_owner_match() RETURNS TRIGGER AS $$
DECLARE
    seat_holder BIGINT;
BEGIN
    SELECT holder_user_id INTO seat_holder FROM seats WHERE id = NEW.seat_id;
    IF seat_holder IS NULL OR seat_holder <> NEW.owner_user_id THEN
        RAISE EXCEPTION 'owner_user_id % does not match seat % holder_user_id %', NEW.owner_user_id, NEW.seat_id, seat_holder;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_wish_drafts_owner ON wish_drafts;
CREATE TRIGGER trg_wish_drafts_owner
    BEFORE INSERT OR UPDATE ON wish_drafts
    FOR EACH ROW EXECUTE FUNCTION fn_enforce_seat_owner_match();

DROP TRIGGER IF EXISTS trg_sealed_wishes_owner ON sealed_wishes;
CREATE TRIGGER trg_sealed_wishes_owner
    BEFORE INSERT OR UPDATE ON sealed_wishes
    FOR EACH ROW EXECUTE FUNCTION fn_enforce_seat_owner_match();

-- 4) SMS subscription lease + UNKNOWN query-only state + optimistic consent version
ALTER TABLE sms_subscriptions
    ADD COLUMN IF NOT EXISTS version BIGINT NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS lease_owner TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS lease_until TIMESTAMPTZ NULL,
    ADD COLUMN IF NOT EXISTS lease_version BIGINT NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS query_attempts SMALLINT NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS next_attempt_at TIMESTAMPTZ NULL;

ALTER TABLE sms_subscriptions
    DROP CONSTRAINT IF EXISTS sms_subscriptions_status_check;
ALTER TABLE sms_subscriptions
    ADD CONSTRAINT sms_subscriptions_status_check CHECK (
        status IN ('ACTIVE', 'SENDING', 'UNKNOWN_PENDING_QUERY', 'CANCELLED', 'SENT', 'FAILED_FINAL', 'PURGED')
    );

-- 5) SMS phone-level rate-limit index
CREATE INDEX IF NOT EXISTS idx_sms_verifications_phone_time
    ON sms_verifications (phone_hash, created_at DESC);

-- 6) Track single absorbed commission per order at most once across partial/multi refunds
CREATE UNIQUE INDEX IF NOT EXISTS uq_refunds_single_absorbed_commission
    ON refunds (order_id)
    WHERE company_absorbed_commission_fen > 0;
