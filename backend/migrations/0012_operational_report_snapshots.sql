CREATE TABLE IF NOT EXISTS operational_report_snapshots (
    slot SMALLINT PRIMARY KEY CHECK (slot BETWEEN 1 AND 96),
    token UUID NOT NULL UNIQUE,
    requester TEXT NOT NULL,
    filters TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL CHECK (expires_at > created_at),
    payload JSONB NOT NULL CHECK (octet_length(payload::text) <= 2097152)
);
CREATE INDEX IF NOT EXISTS operational_report_snapshots_expiry_idx
    ON operational_report_snapshots(expires_at);
