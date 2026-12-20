ALTER TABLE hope_bill_imports ADD COLUMN import_source TEXT NOT NULL DEFAULT 'OPERATOR_REVIEW'
    CHECK (import_source IN ('OPERATOR_REVIEW', 'MOCK_FIXTURE'));

CREATE TABLE hope_daily_finance_runs (
    mchid TEXT NOT NULL,
    appid TEXT NOT NULL,
    day DATE NOT NULL,
    job_kind TEXT NOT NULL CHECK (job_kind IN ('LOCAL_SCAN','MOCK_TX_BILL')),
    status TEXT NOT NULL CHECK (status IN ('RUNNING','CHECKED','WAITING_BILL','INVALID_FIXTURE','IMPORTED','ALREADY_IMPORTED','EXISTING_REVIEWED')),
    finished_at TIMESTAMPTZ,
    PRIMARY KEY(mchid, appid, day, job_kind)
);

CREATE TABLE hope_financial_watch (
    id BIGSERIAL PRIMARY KEY,
    mchid TEXT NOT NULL,
    appid TEXT NOT NULL,
    signal TEXT NOT NULL,
    event_key TEXT NOT NULL,
    order_ref TEXT NOT NULL,
    local_state TEXT NOT NULL,
    present BOOLEAN NOT NULL DEFAULT TRUE,
    first_seen_at TIMESTAMPTZ NOT NULL,
    last_seen_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    occurrences INTEGER NOT NULL DEFAULT 1,
    UNIQUE (mchid,appid,signal,event_key)
);

CREATE INDEX hope_financial_watch_active_idx ON hope_financial_watch(mchid,appid,id) WHERE present;
