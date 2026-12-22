-- No backfill: historical unknown refunds are query-only.
ALTER TABLE refunds ADD COLUMN rejected_request JSONB, ADD COLUMN rejection_recovery_authorized BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE refunds ADD CONSTRAINT recovery_requires_original_rejection CHECK (NOT rejection_recovery_authorized OR rejected_request IS NOT NULL);
