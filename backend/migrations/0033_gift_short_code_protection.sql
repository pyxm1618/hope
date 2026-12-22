ALTER TABLE gift_claim_requests ADD COLUMN verify_code_encrypted TEXT NOT NULL DEFAULT '',
    ADD COLUMN failed_attempts INT NOT NULL DEFAULT 0 CHECK (failed_attempts BETWEEN 0 AND 5);
-- Historical plain codes cannot be sealed by the migrator. Invalidate only pending
-- requests and keep the card; the same recipient may apply again with a new code.
UPDATE gift_claim_requests SET status=CASE WHEN status='PENDING' THEN 'INVALIDATED' ELSE status END, verify_code=''
    WHERE verify_code <> '';
ALTER TABLE gift_claim_requests ADD CONSTRAINT ck_gift_code_protected
    CHECK (verify_code='' OR verify_code LIKE 'v1:%');
CREATE TABLE gift_claim_confirmation_windows (
    author_user_id BIGINT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    starts_at TIMESTAMPTZ NOT NULL,
    used INT NOT NULL CHECK (used BETWEEN 1 AND 40)
);
