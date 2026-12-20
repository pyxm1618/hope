CREATE TABLE IF NOT EXISTS privacy_recovery_replayed (
    event_id UUID PRIMARY KEY,
    backup_id TEXT NOT NULL,
    manifest_hash TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('REVOKE_INVITE','DELETE_OWN','CANCEL_SMS')),
    confirmed_at TIMESTAMPTZ NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('applied','already_effective','absent_after_backup')),
    replayed_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
