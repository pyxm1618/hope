-- Existing in-flight unscoped OTPs expire naturally. Live consumption requires this scope.
ALTER TABLE sms_verifications ADD COLUMN IF NOT EXISTS experience_id BIGINT REFERENCES experiences(id);
CREATE INDEX IF NOT EXISTS idx_sms_verify_day ON sms_verifications(created_at);
