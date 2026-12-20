-- HOPE V1 Round-4 Hardening & Full Legacy-0001 Constraint Backfill Migration
-- Idempotently upgrades both fresh DBs and legacy DBs originally created by commit 8f0a581.

-- 1) Durable job escalation flag so crash between job retirement & business escalation recovers cleanly
ALTER TABLE background_jobs
    ADD COLUMN IF NOT EXISTS needs_escalation BOOLEAN NOT NULL DEFAULT FALSE;

CREATE INDEX IF NOT EXISTS idx_background_jobs_needs_escalation
    ON background_jobs (id)
    WHERE status = 'FAILED' AND needs_escalation = TRUE;

-- Old CLOSED rows predate strict terminal attribution checks. Keep the old fact
-- in audit, reserve the refund again, and reconcile it before releasing quota.
ALTER TABLE refunds ADD COLUMN IF NOT EXISTS attribution_verified_at TIMESTAMPTZ NULL;
INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, metadata_json, created_at)
SELECT 'SYSTEM', 'MIGRATOR', 'LEGACY_CLOSED_REFUND_REQUIRES_VERIFICATION', 'REFUND', out_refund_no,
       jsonb_build_object('previous_status', status, 'previous_wx_refund_id', wx_refund_id), CURRENT_TIMESTAMP
FROM refunds WHERE status = 'CLOSED' AND attribution_verified_at IS NULL;
UPDATE refunds SET status = 'UNKNOWN_PENDING_QUERY', external_dispatched = TRUE,
    last_error = 'LEGACY_CLOSED_ATTRIBUTION_UNVERIFIED', updated_at = CURRENT_TIMESTAMP
WHERE status = 'CLOSED' AND attribution_verified_at IS NULL;

-- Durable recovery also covers jobs which failed before this flag existed.
UPDATE background_jobs b SET needs_escalation = TRUE
WHERE b.status = 'FAILED' AND (
    (b.job_type = 'PROFIT_SHARE' AND EXISTS (
        SELECT 1 FROM profit_sharing_intents i WHERE 'split:' || i.out_trade_no = b.dedupe_key
            AND i.status IN ('PENDING', 'PROCESSING', 'FAILED')))
    OR (b.job_type IN ('REFUND_EXECUTE', 'REFUND_RECONCILE_SLOW') AND EXISTS (
        SELECT 1 FROM refunds r WHERE b.dedupe_key IN ('refund:' || r.out_refund_no, 'refund_slow:' || r.out_refund_no)
            AND r.status IN ('PENDING', 'PROCESSING', 'UNKNOWN_PENDING_QUERY')))
);
INSERT INTO background_jobs (job_type, dedupe_key, payload_json, status, run_after,
    attempts, max_attempts, created_at, updated_at)
SELECT 'REFUND_RECONCILE_SLOW', 'refund_slow:' || r.out_refund_no,
       jsonb_build_object('refund_id', r.id, 'out_refund_no', r.out_refund_no),
       'PENDING', CURRENT_TIMESTAMP + INTERVAL '6 hours', 0, 28, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
FROM refunds r WHERE r.status = 'UNKNOWN_PENDING_QUERY' AND r.channel = 'WECHAT_API'
    AND NOT EXISTS (SELECT 1 FROM background_jobs b WHERE b.dedupe_key = 'refund_slow:' || r.out_refund_no)
ON CONFLICT (dedupe_key) DO NOTHING;

-- 2) Backfill ALL invariants added to 0001 after the early layout was shipped.
-- Constraint lookup is scoped to the actual table, never a global conname lookup:
-- multiple databases/schemas can legitimately use identical constraint names.
-- Constraints are validated against existing rows. Invalid historical data aborts the
-- migration atomically; it is never deleted or silently repaired to pass a constraint.
DO $$
DECLARE c RECORD;
BEGIN
    FOR c IN SELECT * FROM (VALUES
        ('users', 'ck_users_env_mode', 'CHECK (env_mode IN (''mock'', ''live''))'),
        ('orders', 'ck_orders_pricing_formula', 'CHECK (amount_fen = 1000 + 500 * (seat_count - 2))'),
        ('orders', 'ck_orders_currency', 'CHECK (currency = ''CNY'')'),
        ('orders', 'ck_orders_commission_rule', 'CHECK (commission_rule_version IN (''NONE'', ''FIXED_300_V1''))'),
        ('orders', 'ck_orders_commission_invariants', 'CHECK (
            (commission_fen = 0 AND commission_rule_version = ''NONE'' AND profit_sharing_enabled = FALSE)
            OR (commission_fen = 300 AND commission_rule_version = ''FIXED_300_V1''
                AND profit_sharing_enabled = TRUE AND entry_source = ''DIRECT_SCAN''
                AND promo_entitlement_id IS NOT NULL AND distributor_id IS NOT NULL
                AND distributor_openid <> '''' AND receiver_snapshot_json <> ''{}''::jsonb))'),
        ('orders', 'ck_orders_paid_evidence', 'CHECK (pay_status <> ''PAID'' OR (
            transaction_id IS NOT NULL AND transaction_id <> ''''
            AND paid_at IS NOT NULL AND write_deadline_at IS NOT NULL))'),
        ('profit_sharing_intents', 'ck_psi_rule', 'CHECK (rule_version = ''FIXED_300_V1'')'),
        ('profit_sharing_intents', 'ck_psi_receiver_type', 'CHECK (receiver_type = ''PERSONAL_OPENID'')'),
        ('profit_sharing_intents', 'ck_psi_receiver_openid', 'CHECK (receiver_openid <> '''')'),
        ('profit_sharing_intents', 'ck_psi_success_evidence', 'CHECK (status <> ''SUCCESS'' OR (
            receiver_success_at IS NOT NULL AND wx_detail_id <> ''''))'),
        ('refunds', 'ck_refunds_absorbed_commission', 'CHECK (company_absorbed_commission_fen IN (0, 300))'),
        ('refunds', 'ck_refunds_closed_verified', 'CHECK (status <> ''CLOSED'' OR attribution_verified_at IS NOT NULL)'),
        ('seats', 'ck_seats_index_range', 'CHECK (seat_index BETWEEN 1 AND 6)'),
        ('seats', 'ck_seats_role_invariants', 'CHECK (
            (role = ''BUYER'' AND seat_index = 1 AND mode = ''SELF_WRITE''
                AND status = ''CLAIMED'' AND holder_user_id IS NOT NULL)
            OR (role = ''COMPANION'' AND seat_index BETWEEN 2 AND 6))'),
        ('gifted_wishes', 'ck_gifted_wishes_seat_mode', 'CHECK (seat_mode = ''GIFT_BY_BUYER'')'),
        ('wish_drafts', 'ck_wish_drafts_seat_mode', 'CHECK (seat_mode = ''SELF_WRITE'')'),
        ('sealed_wishes', 'ck_sealed_wishes_seat_mode', 'CHECK (seat_mode = ''SELF_WRITE'')'),
        ('deletion_requests', 'ck_deletion_impact_acknowledged', 'CHECK (impact_acknowledged = TRUE)'),
        ('deletion_requests', 'ck_deletion_completed_time', 'CHECK (status <> ''COMPLETED'' OR executed_at IS NOT NULL)'),
        ('background_jobs', 'ck_jobs_attempts', 'CHECK (attempts >= 0)'),
        ('background_jobs', 'ck_jobs_max_attempts', 'CHECK (max_attempts >= 1)'),
        ('experiences', 'uq_experiences_id_unlock', 'UNIQUE (id, unlock_date)'),
        ('seats', 'uq_seats_id_experience', 'UNIQUE (id, experience_id)'),
        ('seats', 'uq_seats_id_exp_mode', 'UNIQUE (id, experience_id, mode)'),
        ('sealed_wishes', 'uq_sealed_wishes_id_owner', 'UNIQUE (id, owner_user_id)')
    ) AS constraints_to_add(table_name, constraint_name, definition)
    LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_constraint
            WHERE conrelid = to_regclass(c.table_name) AND conname = c.constraint_name) THEN
            EXECUTE format('ALTER TABLE %I ADD CONSTRAINT %I %s',
                c.table_name, c.constraint_name, c.definition);
        END IF;
    END LOOP;

    FOR c IN SELECT * FROM (VALUES
        ('promo_entitlements', 'fk_promo_entitlements_locked_order',
            'FOREIGN KEY (locked_order_id) REFERENCES orders(id)'),
        ('promo_entitlements', 'fk_promo_entitlements_consumed_order',
            'FOREIGN KEY (consumed_order_id) REFERENCES orders(id)'),
        ('seat_invites', 'fk_seat_invites_seat_experience',
            'FOREIGN KEY (seat_id, experience_id) REFERENCES seats(id, experience_id)'),
        ('gifted_wishes', 'fk_gifted_wishes_seat_mode',
            'FOREIGN KEY (seat_id, experience_id, seat_mode) REFERENCES seats(id, experience_id, mode)'),
        ('wish_drafts', 'fk_wish_drafts_seat_mode',
            'FOREIGN KEY (seat_id, experience_id, seat_mode) REFERENCES seats(id, experience_id, mode)'),
        ('sealed_wishes', 'fk_sealed_wishes_seat_mode',
            'FOREIGN KEY (seat_id, experience_id, seat_mode) REFERENCES seats(id, experience_id, mode)'),
        ('sealed_wishes', 'fk_sealed_wishes_unlock',
            'FOREIGN KEY (experience_id, unlock_date) REFERENCES experiences(id, unlock_date)'),
        ('shared_sentences', 'fk_shared_sentences_seat_experience',
            'FOREIGN KEY (seat_id, experience_id) REFERENCES seats(id, experience_id)'),
        ('free_blessings', 'fk_free_blessings_unlock',
            'FOREIGN KEY (experience_id, unlock_date) REFERENCES experiences(id, unlock_date)'),
        ('wish_openings', 'fk_wish_openings_owner',
            'FOREIGN KEY (sealed_wish_id, owner_user_id) REFERENCES sealed_wishes(id, owner_user_id)'),
        ('wish_outcomes', 'fk_wish_outcomes_owner',
            'FOREIGN KEY (sealed_wish_id, owner_user_id) REFERENCES sealed_wishes(id, owner_user_id)'),
        ('sms_subscriptions', 'fk_sms_subscriptions_unlock',
            'FOREIGN KEY (experience_id, unlock_date) REFERENCES experiences(id, unlock_date)')
    ) AS foreign_keys_to_add(table_name, constraint_name, definition)
    LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_constraint
            WHERE conrelid = to_regclass(c.table_name) AND conname = c.constraint_name) THEN
            EXECUTE format('ALTER TABLE %I ADD CONSTRAINT %I %s',
                c.table_name, c.constraint_name, c.definition);
        END IF;
    END LOOP;

    IF EXISTS (SELECT 1 FROM seats s JOIN experiences e ON e.id = s.experience_id
        WHERE s.seat_index > e.seat_count
            OR (s.role = 'BUYER' AND s.holder_user_id IS DISTINCT FROM e.buyer_user_id)) THEN
        RAISE EXCEPTION 'Legacy seat capacity/buyer mismatch; verify historical data before upgrading';
    END IF;
END $$;

ALTER TABLE refunds ALTER COLUMN status SET DEFAULT 'PENDING';

CREATE UNIQUE INDEX IF NOT EXISTS uq_seats_single_buyer
    ON seats (experience_id)
    WHERE role = 'BUYER';

-- Ensure seat capacity trigger exists on legacy upgraded DBs too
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
    IF NEW.role = 'BUYER' AND NEW.holder_user_id IS DISTINCT FROM exp_buyer_id THEN
        RAISE EXCEPTION 'BUYER seat holder must match experience buyer_user_id';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_seats_capacity ON seats;
CREATE TRIGGER trg_seats_capacity
    BEFORE INSERT OR UPDATE ON seats
    FOR EACH ROW EXECUTE FUNCTION fn_enforce_seat_capacity();
