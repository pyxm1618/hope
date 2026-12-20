ALTER TABLE hope_bill_imports DROP CONSTRAINT hope_bill_imports_import_source_check;
ALTER TABLE hope_bill_imports ADD CONSTRAINT hope_bill_imports_import_source_check
    CHECK (import_source IN ('OPERATOR_REVIEW','MOCK_FIXTURE','WECHAT_OFFICIAL'));

CREATE TABLE hope_wechat_bill_fetch (
    mchid TEXT NOT NULL,
    appid TEXT NOT NULL,
    bill_day DATE NOT NULL,
    bill_kind TEXT NOT NULL CHECK (bill_kind IN ('TRANSACTION','SPLIT')),
    status TEXT NOT NULL CHECK (status IN ('RUNNING','IMPORTED','ALREADY_IMPORTED','WAITING_BILL',
        'TEMP_UNAVAILABLE','FETCH_ERROR','INTEGRITY_FAILED','FORMAT_REVIEW','SOURCE_CONFLICT')),
    attempts INTEGER NOT NULL CHECK (attempts > 0),
    attempt_day DATE NOT NULL,
    lease_version BIGINT NOT NULL DEFAULT 1,
    next_attempt_at TIMESTAMPTZ NOT NULL,
    last_attempt_at TIMESTAMPTZ NOT NULL,
    completed_at TIMESTAMPTZ NULL,
    PRIMARY KEY(mchid,appid,bill_day,bill_kind)
);
