CREATE TABLE hope_bill_imports (
    id BIGSERIAL PRIMARY KEY,
    mchid TEXT NOT NULL,
    bill_day DATE NOT NULL,
    bill_kind TEXT NOT NULL CHECK (bill_kind IN ('TRANSACTION', 'SPLIT')),
    format TEXT NOT NULL,
    content_digest TEXT NOT NULL CHECK (length(content_digest) = 64),
    file_digest TEXT NOT NULL CHECK (length(file_digest) = 64),
    row_count INTEGER NOT NULL CHECK (row_count >= 0),
    imported_by TEXT NOT NULL,
    imported_at TIMESTAMPTZ NOT NULL,
    checked_at TIMESTAMPTZ NOT NULL,
    UNIQUE (mchid, bill_day, bill_kind)
);

CREATE TABLE hope_bill_rows (
    bill_id BIGINT NOT NULL REFERENCES hope_bill_imports(id),
    event_kind TEXT NOT NULL CHECK (event_kind IN ('PAYMENT', 'REFUND', 'SPLIT', 'SPLIT_RETURN', 'REVOKED')),
    event_key TEXT NOT NULL,
    evidence JSONB NOT NULL,
    PRIMARY KEY (bill_id, event_kind, event_key)
);

CREATE TABLE hope_bill_differences (
    id BIGSERIAL PRIMARY KEY,
    bill_id BIGINT NOT NULL REFERENCES hope_bill_imports(id),
    event_kind TEXT NOT NULL,
    event_key TEXT NOT NULL,
    reason TEXT NOT NULL,
    evidence JSONB NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('OPEN', 'IN_REVIEW', 'WAITING_EXTERNAL', 'RESOLVED')),
    present BOOLEAN NOT NULL DEFAULT TRUE,
    occurrences INTEGER NOT NULL DEFAULT 1,
    first_seen_at TIMESTAMPTZ NOT NULL,
    last_checked_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    assignee TEXT NOT NULL DEFAULT '',
    next_step TEXT NOT NULL DEFAULT '',
    UNIQUE(bill_id, event_kind, event_key, reason)
);

CREATE INDEX hope_bill_diff_status_idx ON hope_bill_differences (bill_id, status, id);
CREATE INDEX hope_bill_order_paid_idx ON orders (payment_mchid, payment_appid, paid_at) WHERE pay_status IN ('PAID','REFUNDED');
CREATE INDEX hope_bill_refund_request_idx ON refunds (requested_at) WHERE channel='WECHAT_API';
