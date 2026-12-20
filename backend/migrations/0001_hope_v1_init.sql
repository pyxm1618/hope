-- HOPE V1 PostgreSQL schema (compatible with PostgreSQL 14-18; production target PostgreSQL 18)
-- Business timezone: Asia/Shanghai
-- Money: integer fen; Instants: timestamptz; Unlock date: date

CREATE TABLE IF NOT EXISTS identity_realm (
    id SMALLINT PRIMARY KEY CHECK (id = 1),
    realm_key TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id BIGSERIAL PRIMARY KEY,
    env_mode TEXT NOT NULL CHECK (env_mode IN ('mock', 'live')),
    appid TEXT NOT NULL,
    openid TEXT NOT NULL,
    display_alias TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    UNIQUE (env_mode, appid, openid)
);

CREATE TABLE IF NOT EXISTS distributors (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT REFERENCES users(id),
    openid TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL DEFAULT '',
    phone_encrypted TEXT NOT NULL DEFAULT '',
    real_name_encrypted TEXT NOT NULL DEFAULT '',
    identity_verified BOOLEAN NOT NULL DEFAULT FALSE,
    receiver_added BOOLEAN NOT NULL DEFAULT FALSE,
    receiver_add_error TEXT NOT NULL DEFAULT '',
    receiver_verified_at TIMESTAMPTZ NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'SUSPENDED')),
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS promo_codes (
    id BIGSERIAL PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    label TEXT NOT NULL DEFAULT '',
    batch_name TEXT NOT NULL DEFAULT '',
    activation_token TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'UNBOUND' CHECK (status IN ('UNBOUND', 'BOUND', 'DISABLED')),
    distributor_id BIGINT NULL REFERENCES distributors(id),
    distributor_openid TEXT NOT NULL DEFAULT '',
    expires_at TIMESTAMPTZ NULL,
    bound_at TIMESTAMPTZ NULL,
    disabled_reason TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_promo_codes_active_distributor
    ON promo_codes (distributor_openid)
    WHERE distributor_openid <> '' AND status = 'BOUND';

CREATE TABLE IF NOT EXISTS promo_entitlements (
    id BIGSERIAL PRIMARY KEY,
    token TEXT NOT NULL UNIQUE,
    buyer_user_id BIGINT NOT NULL REFERENCES users(id),
    buyer_openid TEXT NOT NULL,
    entry_type TEXT NOT NULL CHECK (entry_type IN ('DIRECT_SCAN')),
    promo_code_id BIGINT NOT NULL REFERENCES promo_codes(id),
    promo_code TEXT NOT NULL,
    distributor_id BIGINT NOT NULL REFERENCES distributors(id),
    distributor_openid TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'LOCKED', 'CONSUMED', 'EXPIRED', 'REVOKED')),
    locked_order_id BIGINT NULL,
    consumed_order_id BIGINT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_promo_entitlements_buyer
    ON promo_entitlements (buyer_user_id, status, expires_at);

CREATE TABLE IF NOT EXISTS orders (
    id BIGSERIAL PRIMARY KEY,
    out_trade_no TEXT NOT NULL UNIQUE,
    transaction_id TEXT NULL,
    buyer_user_id BIGINT NOT NULL REFERENCES users(id),
    buyer_openid TEXT NOT NULL,
    checkout_intent TEXT NOT NULL,
    entry_source TEXT NOT NULL CHECK (entry_source IN ('DIRECT_SCAN', 'ORGANIC', 'SHARE', 'RENEWAL')),
    promo_entitlement_id BIGINT NULL REFERENCES promo_entitlements(id),
    promo_code TEXT NOT NULL DEFAULT '',
    distributor_id BIGINT NULL REFERENCES distributors(id),
    distributor_openid TEXT NOT NULL DEFAULT '',
    receiver_snapshot_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    pricing_version TEXT NOT NULL DEFAULT 'HOPE_V1_2026',
    commission_rule_version TEXT NOT NULL DEFAULT 'NONE' CHECK (commission_rule_version IN ('NONE', 'FIXED_300_V1')),
    after_sales_terms_version TEXT NOT NULL,
    after_sales_agreed_at TIMESTAMPTZ NOT NULL,
    seat_count SMALLINT NOT NULL CHECK (seat_count BETWEEN 2 AND 6),
    quantity SMALLINT NOT NULL DEFAULT 1 CHECK (quantity = 1),
    amount_fen INTEGER NOT NULL,
    payer_total_fen INTEGER NULL,
    currency TEXT NOT NULL DEFAULT 'CNY' CHECK (currency = 'CNY'),
    commission_fen INTEGER NOT NULL DEFAULT 0 CHECK (commission_fen IN (0, 300)),
    profit_sharing_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    payment_channel TEXT NOT NULL DEFAULT 'h5',
    payment_appid TEXT NOT NULL,
    payment_mchid TEXT NOT NULL,
    unlock_date DATE NOT NULL,
    quote_valid_until TIMESTAMPTZ NOT NULL,
    order_expires_at TIMESTAMPTZ NOT NULL,
    pay_status TEXT NOT NULL DEFAULT 'UNPAID' CHECK (pay_status IN ('UNPAID', 'PAID', 'CLOSED', 'REFUNDED', 'ANOMALY_REVIEW')),
    anomaly_reason TEXT NOT NULL DEFAULT '',
    paid_at TIMESTAMPTZ NULL,
    first_confirmed_at TIMESTAMPTZ NULL,
    write_deadline_at TIMESTAMPTZ NULL,
    pay_params_json JSONB NULL,
    prepay_error TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    -- Enforce exact tier pricing formula: 1000 + 500 * (seat_count - 2)
    CONSTRAINT ck_orders_pricing_formula CHECK (amount_fen = 1000 + 500 * (seat_count - 2)),
    -- Enforce commission, rule version, entry source, profit_sharing flag & attribution snapshot consistency
    CONSTRAINT ck_orders_commission_invariants CHECK (
        (
            commission_fen = 0
            AND commission_rule_version = 'NONE'
            AND profit_sharing_enabled = FALSE
        )
        OR (
            commission_fen = 300
            AND commission_rule_version = 'FIXED_300_V1'
            AND profit_sharing_enabled = TRUE
            AND entry_source = 'DIRECT_SCAN'
            AND promo_entitlement_id IS NOT NULL
            AND distributor_id IS NOT NULL
            AND distributor_openid <> ''
            AND receiver_snapshot_json <> '{}'::jsonb
        )
    ),
    -- PAID orders must carry full payment evidence
    CONSTRAINT ck_orders_paid_evidence CHECK (
        pay_status <> 'PAID'
        OR (
            transaction_id IS NOT NULL
            AND transaction_id <> ''
            AND paid_at IS NOT NULL
            AND write_deadline_at IS NOT NULL
        )
    )
);

-- Link promo_entitlements order references via deferred/standard foreign keys
ALTER TABLE promo_entitlements
    ADD CONSTRAINT fk_promo_entitlements_locked_order FOREIGN KEY (locked_order_id) REFERENCES orders(id),
    ADD CONSTRAINT fk_promo_entitlements_consumed_order FOREIGN KEY (consumed_order_id) REFERENCES orders(id);

CREATE UNIQUE INDEX IF NOT EXISTS uq_orders_buyer_checkout_intent
    ON orders (buyer_user_id, checkout_intent);

CREATE UNIQUE INDEX IF NOT EXISTS uq_orders_transaction_id
    ON orders (transaction_id)
    WHERE transaction_id IS NOT NULL AND transaction_id <> '';

CREATE UNIQUE INDEX IF NOT EXISTS uq_orders_active_entitlement
    ON orders (promo_entitlement_id)
    WHERE promo_entitlement_id IS NOT NULL AND pay_status IN ('UNPAID', 'PAID', 'REFUNDED', 'ANOMALY_REVIEW');

CREATE INDEX IF NOT EXISTS idx_orders_buyer_created
    ON orders (buyer_user_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_orders_distributor_created
    ON orders (distributor_openid, created_at DESC)
    WHERE distributor_openid <> '';

CREATE TABLE IF NOT EXISTS profit_sharing_intents (
    id BIGSERIAL PRIMARY KEY,
    order_id BIGINT NOT NULL UNIQUE REFERENCES orders(id),
    out_trade_no TEXT NOT NULL,
    transaction_id TEXT NOT NULL,
    out_order_no TEXT NOT NULL UNIQUE,
    unfreeze_out_order_no TEXT NULL UNIQUE,
    rule_version TEXT NOT NULL DEFAULT 'FIXED_300_V1' CHECK (rule_version = 'FIXED_300_V1'),
    receiver_type TEXT NOT NULL DEFAULT 'PERSONAL_OPENID' CHECK (receiver_type = 'PERSONAL_OPENID'),
    receiver_openid TEXT NOT NULL CHECK (receiver_openid <> ''),
    amount_fen INTEGER NOT NULL CHECK (amount_fen = 300),
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (
        status IN ('PENDING', 'PAUSED', 'PROCESSING', 'SUCCESS', 'FAILED', 'UNFREEZING', 'UNFROZEN', 'CANCELLED', 'MANUAL_REVIEW')
    ),
    wx_order_id TEXT NOT NULL DEFAULT '',
    wx_detail_id TEXT NOT NULL DEFAULT '',
    unfreeze_executed BOOLEAN NOT NULL DEFAULT FALSE,
    attempts INTEGER NOT NULL DEFAULT 0,
    eligible_at TIMESTAMPTZ NOT NULL,
    first_requested_at TIMESTAMPTZ NULL,
    receiver_success_at TIMESTAMPTZ NULL,
    actual_arrival_at TIMESTAMPTZ NULL,
    last_error TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    -- SUCCESS strictly requires receiver detail evidence
    CONSTRAINT ck_psi_success_evidence CHECK (
        status <> 'SUCCESS'
        OR (receiver_success_at IS NOT NULL AND wx_detail_id <> '')
    )
);

CREATE TABLE IF NOT EXISTS profit_sharing_logs (
    id BIGSERIAL PRIMARY KEY,
    order_id BIGINT NOT NULL REFERENCES orders(id),
    intent_id BIGINT NULL REFERENCES profit_sharing_intents(id),
    out_trade_no TEXT NOT NULL,
    out_order_no TEXT NOT NULL,
    action TEXT NOT NULL,
    http_status INTEGER NOT NULL DEFAULT 0,
    response_body TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS after_sales_appeals (
    id BIGSERIAL PRIMARY KEY,
    appeal_no TEXT NOT NULL UNIQUE,
    order_id BIGINT NOT NULL REFERENCES orders(id),
    appellant_user_id BIGINT NOT NULL REFERENCES users(id),
    reason_code TEXT NOT NULL,
    reason_detail TEXT NOT NULL,
    evidence_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    status TEXT NOT NULL DEFAULT 'SUBMITTED' CHECK (
        status IN ('SUBMITTED', 'UNDER_REVIEW', 'APPROVED_REFUND', 'MANUAL_CHANNEL_REQUIRED', 'REJECTED', 'COMPLETED')
    ),
    exceeds_365_days BOOLEAN NOT NULL DEFAULT FALSE,
    reviewer_id TEXT NOT NULL DEFAULT '',
    resolution_note TEXT NOT NULL DEFAULT '',
    approved_refund_fen INTEGER NULL,
    reviewed_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_appeals_order ON after_sales_appeals (order_id, created_at DESC);

CREATE TABLE IF NOT EXISTS refunds (
    id BIGSERIAL PRIMARY KEY,
    out_refund_no TEXT NOT NULL UNIQUE,
    wx_refund_id TEXT NOT NULL DEFAULT '',
    order_id BIGINT NOT NULL REFERENCES orders(id),
    appeal_id BIGINT NULL REFERENCES after_sales_appeals(id),
    channel TEXT NOT NULL DEFAULT 'WECHAT_API' CHECK (channel IN ('WECHAT_API', 'MANUAL_OFFLINE')),
    requested_fen INTEGER NOT NULL CHECK (requested_fen > 0),
    actual_refund_fen INTEGER NULL,
    split_already_succeeded BOOLEAN NOT NULL DEFAULT FALSE,
    company_absorbed_commission_fen INTEGER NOT NULL DEFAULT 0 CHECK (company_absorbed_commission_fen IN (0, 300)),
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (
        status IN ('PENDING', 'PROCESSING', 'SUCCESS', 'CLOSED', 'ABNORMAL', 'MANUAL_COMPLETED')
    ),
    manual_voucher TEXT NOT NULL DEFAULT '',
    last_error TEXT NOT NULL DEFAULT '',
    requested_at TIMESTAMPTZ NOT NULL,
    succeeded_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT ck_refunds_success_evidence CHECK (
        status NOT IN ('SUCCESS', 'MANUAL_COMPLETED')
        OR (actual_refund_fen IS NOT NULL AND actual_refund_fen > 0 AND succeeded_at IS NOT NULL)
    )
);

CREATE INDEX IF NOT EXISTS idx_refunds_order ON refunds (order_id, created_at DESC);

CREATE TABLE IF NOT EXISTS experiences (
    id BIGSERIAL PRIMARY KEY,
    experience_no TEXT NOT NULL UNIQUE,
    order_id BIGINT NOT NULL UNIQUE REFERENCES orders(id),
    buyer_user_id BIGINT NOT NULL REFERENCES users(id),
    seat_count SMALLINT NOT NULL CHECK (seat_count BETWEEN 2 AND 6),
    unlock_date DATE NOT NULL,
    paid_at TIMESTAMPTZ NOT NULL,
    write_deadline_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    UNIQUE (id, unlock_date)
);

CREATE INDEX IF NOT EXISTS idx_experiences_unlock_date ON experiences (unlock_date);

CREATE TABLE IF NOT EXISTS seats (
    id BIGSERIAL PRIMARY KEY,
    experience_id BIGINT NOT NULL REFERENCES experiences(id),
    seat_index SMALLINT NOT NULL CHECK (seat_index BETWEEN 1 AND 6),
    role TEXT NOT NULL CHECK (role IN ('BUYER', 'COMPANION')),
    mode TEXT NOT NULL DEFAULT 'UNASSIGNED' CHECK (mode IN ('SELF_WRITE', 'GIFT_BY_BUYER', 'UNASSIGNED')),
    status TEXT NOT NULL DEFAULT 'AVAILABLE' CHECK (status IN ('AVAILABLE', 'INVITED', 'CLAIMED', 'GIFT_SEALED', 'EXPIRED')),
    holder_user_id BIGINT NULL REFERENCES users(id),
    holder_display_name TEXT NOT NULL DEFAULT '',
    buyer_private_memo_encrypted TEXT NOT NULL DEFAULT '',
    version INTEGER NOT NULL DEFAULT 1,
    claimed_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    UNIQUE (experience_id, seat_index),
    UNIQUE (id, experience_id),
    UNIQUE (id, experience_id, mode),
    -- Buyer seat is strictly seat_index=1, SELF_WRITE, CLAIMED, with non-null holder
    CONSTRAINT ck_seats_role_invariants CHECK (
        (
            role = 'BUYER'
            AND seat_index = 1
            AND mode = 'SELF_WRITE'
            AND status = 'CLAIMED'
            AND holder_user_id IS NOT NULL
        )
        OR (
            role = 'COMPANION'
            AND seat_index BETWEEN 2 AND 6
        )
    )
);

-- Enforce single BUYER seat per experience
CREATE UNIQUE INDEX IF NOT EXISTS uq_seats_single_buyer
    ON seats (experience_id)
    WHERE role = 'BUYER';

-- Enforce one person holds at most one seat per experience
CREATE UNIQUE INDEX IF NOT EXISTS uq_seats_experience_holder
    ON seats (experience_id, holder_user_id)
    WHERE holder_user_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_seats_holder ON seats (holder_user_id) WHERE holder_user_id IS NOT NULL;

-- Enforce seat_index <= experiences.seat_count and buyer holder matches experiences.buyer_user_id
CREATE OR REPLACE FUNCTION fn_enforce_seat_capacity() RETURNS TRIGGER AS $$
DECLARE
    exp_seat_count SMALLINT;
    exp_buyer_id BIGINT;
BEGIN
    SELECT seat_count, buyer_user_id INTO exp_seat_count, exp_buyer_id
    FROM experiences WHERE id = NEW.experience_id;
    IF exp_seat_count IS NULL THEN
        RAISE EXCEPTION 'Experience % not found', NEW.experience_id;
    END IF;
    IF NEW.seat_index > exp_seat_count THEN
        RAISE EXCEPTION 'seat_index % exceeds experience seat_count %', NEW.seat_index, exp_seat_count;
    END IF;
    IF NEW.role = 'BUYER' AND NEW.holder_user_id <> exp_buyer_id THEN
        RAISE EXCEPTION 'BUYER seat holder must match experience buyer_user_id';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_seats_capacity ON seats;
CREATE TRIGGER trg_seats_capacity
    BEFORE INSERT OR UPDATE ON seats
    FOR EACH ROW EXECUTE FUNCTION fn_enforce_seat_capacity();

CREATE TABLE IF NOT EXISTS seat_invites (
    id BIGSERIAL PRIMARY KEY,
    seat_id BIGINT NOT NULL,
    experience_id BIGINT NOT NULL,
    seat_version INTEGER NOT NULL,
    token TEXT NOT NULL UNIQUE,
    sender_user_id BIGINT NOT NULL REFERENCES users(id),
    sender_display_name TEXT NOT NULL DEFAULT '',
    recipient_label TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'CLAIMED', 'REVOKED', 'EXPIRED')),
    claimed_by_user_id BIGINT NULL REFERENCES users(id),
    claimed_at TIMESTAMPTZ NULL,
    revoked_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    FOREIGN KEY (seat_id, experience_id) REFERENCES seats(id, experience_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_seat_invites_active_seat
    ON seat_invites (seat_id)
    WHERE status = 'ACTIVE';

CREATE TABLE IF NOT EXISTS sealed_notes (
    id BIGSERIAL PRIMARY KEY,
    experience_id BIGINT NOT NULL REFERENCES experiences(id),
    sender_user_id BIGINT NOT NULL REFERENCES users(id),
    sender_display_name TEXT NOT NULL DEFAULT '',
    recipient_user_id BIGINT NULL REFERENCES users(id),
    attached_invite_id BIGINT NULL REFERENCES seat_invites(id),
    body_encrypted TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'BOUND' CHECK (status IN ('PENDING_CLAIM', 'BOUND', 'UNDELIVERED_VOID')),
    void_reason TEXT NOT NULL DEFAULT '',
    confirmed_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_sealed_notes_sender_recipient
    ON sealed_notes (experience_id, sender_user_id, recipient_user_id)
    WHERE recipient_user_id IS NOT NULL AND status = 'BOUND';

CREATE UNIQUE INDEX IF NOT EXISTS uq_sealed_notes_invite
    ON sealed_notes (attached_invite_id)
    WHERE attached_invite_id IS NOT NULL AND status = 'PENDING_CLAIM';

CREATE INDEX IF NOT EXISTS idx_sealed_notes_recipient
    ON sealed_notes (recipient_user_id, status)
    WHERE recipient_user_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS gifted_wishes (
    id BIGSERIAL PRIMARY KEY,
    seat_id BIGINT NOT NULL UNIQUE,
    experience_id BIGINT NOT NULL,
    seat_mode TEXT NOT NULL DEFAULT 'GIFT_BY_BUYER' CHECK (seat_mode = 'GIFT_BY_BUYER'),
    author_user_id BIGINT NOT NULL REFERENCES users(id),
    author_display_name TEXT NOT NULL DEFAULT '',
    recipient_label TEXT NOT NULL DEFAULT '',
    recipient_user_id BIGINT NULL REFERENCES users(id),
    body_encrypted TEXT NOT NULL,
    active_card_token TEXT NULL UNIQUE,
    active_card_expires_at TIMESTAMPTZ NULL,
    sealed_at TIMESTAMPTZ NOT NULL,
    bound_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    FOREIGN KEY (seat_id, experience_id, seat_mode) REFERENCES seats(id, experience_id, mode)
);

CREATE INDEX IF NOT EXISTS idx_gifted_wishes_recipient
    ON gifted_wishes (recipient_user_id)
    WHERE recipient_user_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS gift_claim_requests (
    id BIGSERIAL PRIMARY KEY,
    gifted_wish_id BIGINT NOT NULL REFERENCES gifted_wishes(id),
    card_token TEXT NOT NULL,
    applicant_user_id BIGINT NOT NULL REFERENCES users(id),
    applicant_display_name TEXT NOT NULL DEFAULT '',
    verify_code TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'CONFIRMED', 'INVALIDATED', 'EXPIRED')),
    expires_at TIMESTAMPTZ NOT NULL,
    confirmed_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_gift_claim_requests_gift
    ON gift_claim_requests (gifted_wish_id, status);

CREATE TABLE IF NOT EXISTS wish_drafts (
    id BIGSERIAL PRIMARY KEY,
    seat_id BIGINT NOT NULL UNIQUE,
    experience_id BIGINT NOT NULL,
    seat_mode TEXT NOT NULL DEFAULT 'SELF_WRITE' CHECK (seat_mode = 'SELF_WRITE'),
    owner_user_id BIGINT NOT NULL REFERENCES users(id),
    draft_version INTEGER NOT NULL DEFAULT 1,
    mode TEXT NOT NULL DEFAULT 'HANDWRITTEN' CHECK (mode IN ('HANDWRITTEN', 'AI_GUIDED')),
    original_input_encrypted TEXT NOT NULL DEFAULT '',
    current_wish_encrypted TEXT NOT NULL DEFAULT '',
    ai_analysis_encrypted TEXT NOT NULL DEFAULT '',
    ai_candidate_encrypted TEXT NOT NULL DEFAULT '',
    ai_cited_turn_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    revisit_question_turn_id BIGINT NULL,
    slots_encrypted TEXT NOT NULL DEFAULT '',
    followup_count SMALLINT NOT NULL DEFAULT 0 CHECK (followup_count BETWEEN 0 AND 4),
    tone_switch_used BOOLEAN NOT NULL DEFAULT FALSE,
    ai_finished BOOLEAN NOT NULL DEFAULT FALSE,
    status TEXT NOT NULL DEFAULT 'EDITING' CHECK (status IN ('EDITING', 'SEALED', 'EXPIRED_PURGED')),
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    FOREIGN KEY (seat_id, experience_id, seat_mode) REFERENCES seats(id, experience_id, mode)
);

CREATE TABLE IF NOT EXISTS ai_turns (
    id BIGSERIAL PRIMARY KEY,
    seat_id BIGINT NOT NULL REFERENCES seats(id),
    draft_id BIGINT NOT NULL REFERENCES wish_drafts(id),
    step_no INTEGER NOT NULL,
    request_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('USER_INITIAL', 'AI_ASK', 'USER_ANSWER', 'AI_DRAFT', 'AI_TONE_REWRITE')),
    followup_index SMALLINT NOT NULL DEFAULT 0,
    content_encrypted TEXT NOT NULL,
    options_encrypted TEXT NOT NULL DEFAULT '',
    metadata_encrypted TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL,
    UNIQUE (seat_id, request_id)
);

CREATE INDEX IF NOT EXISTS idx_ai_turns_seat_step ON ai_turns (seat_id, step_no ASC);

CREATE TABLE IF NOT EXISTS ai_usage_ledger (
    id BIGSERIAL PRIMARY KEY,
    experience_id BIGINT NOT NULL REFERENCES experiences(id),
    seat_id BIGINT NOT NULL REFERENCES seats(id),
    request_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    model_name TEXT NOT NULL,
    attempt_no SMALLINT NOT NULL DEFAULT 1,
    success BOOLEAN NOT NULL,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    estimated_cost_micro_yuan BIGINT NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    error_code TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS shared_sentences (
    id BIGSERIAL PRIMARY KEY,
    experience_id BIGINT NOT NULL,
    seat_id BIGINT NOT NULL,
    author_user_id BIGINT NOT NULL REFERENCES users(id),
    target_user_id BIGINT NOT NULL REFERENCES users(id),
    draft_version INTEGER NOT NULL,
    sentence_encrypted TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'LOCKED', 'INVALIDATED')),
    invalidated_reason TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    FOREIGN KEY (seat_id, experience_id) REFERENCES seats(id, experience_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_shared_sentences_active_pair
    ON shared_sentences (seat_id, target_user_id, draft_version)
    WHERE status IN ('ACTIVE', 'LOCKED');

CREATE INDEX IF NOT EXISTS idx_shared_sentences_target
    ON shared_sentences (target_user_id, status);

CREATE TABLE IF NOT EXISTS shared_responses (
    id BIGSERIAL PRIMARY KEY,
    shared_sentence_id BIGINT NOT NULL REFERENCES shared_sentences(id),
    experience_id BIGINT NOT NULL REFERENCES experiences(id),
    author_user_id BIGINT NOT NULL REFERENCES users(id),
    responder_user_id BIGINT NOT NULL REFERENCES users(id),
    body_encrypted TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'LOCKED', 'INVALIDATED')),
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_shared_responses_sentence
    ON shared_responses (shared_sentence_id, created_at ASC);

CREATE TABLE IF NOT EXISTS sealed_wishes (
    id BIGSERIAL PRIMARY KEY,
    seat_id BIGINT NOT NULL UNIQUE,
    experience_id BIGINT NOT NULL,
    seat_mode TEXT NOT NULL DEFAULT 'SELF_WRITE' CHECK (seat_mode = 'SELF_WRITE'),
    owner_user_id BIGINT NOT NULL REFERENCES users(id),
    ticket_no TEXT NOT NULL UNIQUE,
    blessing_card_token TEXT NOT NULL UNIQUE,
    mode TEXT NOT NULL CHECK (mode IN ('HANDWRITTEN', 'AI_GUIDED')),
    original_input_encrypted TEXT NOT NULL DEFAULT '',
    qa_history_encrypted TEXT NOT NULL DEFAULT '',
    ai_analysis_encrypted TEXT NOT NULL DEFAULT '',
    revisit_question_encrypted TEXT NOT NULL DEFAULT '',
    revisit_old_answer_encrypted TEXT NOT NULL DEFAULT '',
    final_wish_encrypted TEXT NOT NULL,
    ai_assisted_label BOOLEAN NOT NULL DEFAULT FALSE,
    confirmed_by_user_id BIGINT NOT NULL REFERENCES users(id),
    sealed_at TIMESTAMPTZ NOT NULL,
    unlock_date DATE NOT NULL,
    remaining_days_at_seal INTEGER NOT NULL,
    deleted_by_owner BOOLEAN NOT NULL DEFAULT FALSE,
    deleted_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL,
    UNIQUE (id, owner_user_id),
    -- Enforces same seat belongs to same experience and is SELF_WRITE (mutually exclusive with gifted_wishes!)
    FOREIGN KEY (seat_id, experience_id, seat_mode) REFERENCES seats(id, experience_id, mode),
    -- Enforces unlock_date strictly equals experience's shared unlock_date
    FOREIGN KEY (experience_id, unlock_date) REFERENCES experiences(id, unlock_date)
);

CREATE INDEX IF NOT EXISTS idx_sealed_wishes_owner_unlock
    ON sealed_wishes (owner_user_id, unlock_date);

CREATE TABLE IF NOT EXISTS free_blessings (
    id BIGSERIAL PRIMARY KEY,
    sealed_wish_id BIGINT NOT NULL REFERENCES sealed_wishes(id),
    experience_id BIGINT NOT NULL,
    recipient_user_id BIGINT NOT NULL REFERENCES users(id),
    author_user_id BIGINT NOT NULL REFERENCES users(id),
    author_display_name TEXT NOT NULL DEFAULT '',
    body_encrypted TEXT NOT NULL,
    unlock_date DATE NOT NULL,
    confirmed_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    FOREIGN KEY (experience_id, unlock_date) REFERENCES experiences(id, unlock_date)
);

CREATE INDEX IF NOT EXISTS idx_free_blessings_recipient
    ON free_blessings (recipient_user_id, unlock_date);

CREATE TABLE IF NOT EXISTS wish_openings (
    id BIGSERIAL PRIMARY KEY,
    sealed_wish_id BIGINT NOT NULL UNIQUE,
    owner_user_id BIGINT NOT NULL,
    revisit_status TEXT NOT NULL CHECK (revisit_status IN ('ANSWERED', 'SKIPPED', 'NO_QUESTION')),
    revisit_new_answer_encrypted TEXT NOT NULL DEFAULT '',
    opened_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    FOREIGN KEY (sealed_wish_id, owner_user_id) REFERENCES sealed_wishes(id, owner_user_id)
);

CREATE TABLE IF NOT EXISTS wish_outcomes (
    id BIGSERIAL PRIMARY KEY,
    sealed_wish_id BIGINT NOT NULL UNIQUE,
    owner_user_id BIGINT NOT NULL,
    outcome_status TEXT NOT NULL CHECK (outcome_status IN ('ACHIEVED', 'PARTIAL', 'IN_PROGRESS', 'LET_GO')),
    reflection_encrypted TEXT NOT NULL DEFAULT '',
    recorded_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    FOREIGN KEY (sealed_wish_id, owner_user_id) REFERENCES sealed_wishes(id, owner_user_id)
);

CREATE TABLE IF NOT EXISTS sms_verifications (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id),
    phone_hash TEXT NOT NULL,
    phone_encrypted TEXT NOT NULL,
    code_hash TEXT NOT NULL,
    purpose TEXT NOT NULL DEFAULT 'REMINDER_OPT_IN',
    attempts SMALLINT NOT NULL DEFAULT 0,
    verified_at TIMESTAMPTZ NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sms_verifications_user
    ON sms_verifications (user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS sms_subscriptions (
    id BIGSERIAL PRIMARY KEY,
    experience_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL REFERENCES users(id),
    purpose TEXT NOT NULL DEFAULT 'UNLOCK_REMINDER',
    unlock_date DATE NOT NULL,
    phone_hash TEXT NOT NULL,
    phone_encrypted TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'CANCELLED', 'SENT', 'FAILED_FINAL', 'PURGED')),
    attempts SMALLINT NOT NULL DEFAULT 0,
    provider_msg_id TEXT NOT NULL DEFAULT '',
    last_error TEXT NOT NULL DEFAULT '',
    consented_at TIMESTAMPTZ NOT NULL,
    cancelled_at TIMESTAMPTZ NULL,
    sent_at TIMESTAMPTZ NULL,
    phone_purged_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    UNIQUE (experience_id, user_id, purpose, unlock_date),
    -- Enforces unlock_date strictly matches experience's shared unlock_date (prevents dedup bypass!)
    FOREIGN KEY (experience_id, unlock_date) REFERENCES experiences(id, unlock_date)
);

CREATE INDEX IF NOT EXISTS idx_sms_subscriptions_due
    ON sms_subscriptions (status, unlock_date);

CREATE TABLE IF NOT EXISTS sms_delivery_logs (
    id BIGSERIAL PRIMARY KEY,
    subscription_id BIGINT NULL REFERENCES sms_subscriptions(id),
    purpose TEXT NOT NULL,
    provider TEXT NOT NULL,
    provider_msg_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    response_body TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS content_reports (
    id BIGSERIAL PRIMARY KEY,
    reporter_user_id BIGINT NOT NULL REFERENCES users(id),
    target_type TEXT NOT NULL CHECK (target_type IN ('FREE_BLESSING', 'SEALED_NOTE', 'GIFTED_WISH', 'SHARED_RESPONSE', 'OTHER')),
    target_id BIGINT NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'REVIEWED', 'RESOLVED', 'DISMISSED')),
    reviewer_note TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS deletion_requests (
    id BIGSERIAL PRIMARY KEY,
    request_no TEXT NOT NULL UNIQUE,
    user_id BIGINT NOT NULL REFERENCES users(id),
    scope TEXT NOT NULL DEFAULT 'OWN_PRIVATE_CONTENT',
    impact_acknowledged BOOLEAN NOT NULL CHECK (impact_acknowledged = TRUE),
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'COMPLETED')),
    deleted_summary_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    executed_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT ck_deletion_completed_time CHECK (status <> 'COMPLETED' OR executed_at IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS audit_events (
    id BIGSERIAL PRIMARY KEY,
    actor_type TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    resource_type TEXT NOT NULL DEFAULT '',
    resource_id TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    metadata_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_events_type_time ON audit_events (event_type, created_at DESC);

CREATE TABLE IF NOT EXISTS background_jobs (
    id BIGSERIAL PRIMARY KEY,
    job_type TEXT NOT NULL,
    dedupe_key TEXT NOT NULL UNIQUE,
    payload_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'RUNNING', 'SUCCEEDED', 'FAILED', 'CANCELLED', 'PAUSED')),
    run_after TIMESTAMPTZ NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_attempts INTEGER NOT NULL DEFAULT 12 CHECK (max_attempts >= 1),
    lease_owner TEXT NOT NULL DEFAULT '',
    lease_until TIMESTAMPTZ NULL,
    lease_version BIGINT NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_background_jobs_due
    ON background_jobs (status, run_after, id);
