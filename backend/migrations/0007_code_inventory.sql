CREATE TABLE IF NOT EXISTS code_batches (
 id bigserial PRIMARY KEY, request_id text UNIQUE NOT NULL, name text NOT NULL,
 location text NOT NULL DEFAULT '', created_by text NOT NULL, created_at timestamptz NOT NULL
);
ALTER TABLE promo_codes
 ADD COLUMN IF NOT EXISTS inventory_batch_id bigint REFERENCES code_batches(id),
 ADD COLUMN IF NOT EXISTS delivered_at timestamptz,
 ADD COLUMN IF NOT EXISTS delivery_name text NOT NULL DEFAULT '',
 ADD COLUMN IF NOT EXISTS delivery_note text NOT NULL DEFAULT '',
 ADD COLUMN IF NOT EXISTS delivery_operator text NOT NULL DEFAULT '',
 ADD COLUMN IF NOT EXISTS inventory_version integer NOT NULL DEFAULT 1,
 ADD COLUMN IF NOT EXISTS paused_at timestamptz;
CREATE INDEX IF NOT EXISTS idx_promo_inventory_batch ON promo_codes(inventory_batch_id, delivered_at);
CREATE TABLE IF NOT EXISTS code_activation_invites (
 id bigserial PRIMARY KEY, code_id bigint NOT NULL REFERENCES promo_codes(id),
 generation integer NOT NULL, token_digest text UNIQUE NOT NULL, expires_at timestamptz NOT NULL,
 attempts smallint NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 5),
 retired_at timestamptz, UNIQUE(code_id,generation)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_live_code_invite ON code_activation_invites(code_id) WHERE retired_at IS NULL;
CREATE TABLE IF NOT EXISTS code_activation_applications (
 id bigserial PRIMARY KEY, invite_id bigint NOT NULL REFERENCES code_activation_invites(id),
 user_id bigint NOT NULL REFERENCES users(id), short_digest text NOT NULL,
 created_at timestamptz NOT NULL, state text NOT NULL DEFAULT 'PENDING'
 CHECK(state IN ('PENDING','REGISTERING','UNKNOWN','BOUND','RETIRED')),
 UNIQUE(invite_id,user_id), UNIQUE(invite_id,short_digest)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_app_inflight_invite ON code_activation_applications(invite_id)
 WHERE state IN ('REGISTERING','UNKNOWN');
CREATE UNIQUE INDEX IF NOT EXISTS uq_app_inflight_seller ON code_activation_applications(user_id)
 WHERE state IN ('REGISTERING','UNKNOWN');
ALTER TABLE code_activation_applications
 ADD COLUMN IF NOT EXISTS registration_started_at timestamptz,
 ADD COLUMN IF NOT EXISTS registration_attempt integer NOT NULL DEFAULT 0;
