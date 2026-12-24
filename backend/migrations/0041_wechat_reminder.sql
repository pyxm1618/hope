-- No backfill. A phone verification or an OAuth session grants no WeChat consent.
CREATE TABLE wechat_unlock_reminders (
    user_id bigint NOT NULL REFERENCES users(id),
    experience_id bigint NOT NULL REFERENCES experiences(id),
    unlock_date date NOT NULL,
    profile text NOT NULL,
    consent_at timestamptz NOT NULL,
    cancelled_at timestamptz,
    next_check_at timestamptz,
    started_at timestamptz,
    updated_at timestamptz NOT NULL,
    status text NOT NULL CHECK(status IN ('ACTIVE','CANCELLED','SENDING','ACCEPTED','FAILED','UNKNOWN','EXPIRED')),
    msgid text,
    reason text,
    PRIMARY KEY(user_id,experience_id),
    CHECK ((status='ACCEPTED') = (msgid IS NOT NULL)),
    CHECK ((status='CANCELLED') = (cancelled_at IS NOT NULL))
);
CREATE INDEX wechat_unlock_due ON wechat_unlock_reminders(unlock_date)
    WHERE status='ACTIVE';
CREATE TABLE wechat_reminder_workers (
    profile text PRIMARY KEY,
    verified_at timestamptz NOT NULL
);
ALTER TABLE hope_high_cost_windows DROP CONSTRAINT hope_high_cost_windows_operation_check;
ALTER TABLE hope_high_cost_windows ADD CHECK (operation IN ('jssdk','card-render','order-status','wechat-reminder'));
