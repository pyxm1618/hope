-- Reservations are independent from drafts/turns and contain no wish text.
CREATE TABLE ai_seat_budgets (
    seat_id BIGINT PRIMARY KEY REFERENCES seats(id) ON DELETE CASCADE,
    guide_attempts INTEGER NOT NULL DEFAULT 0 CHECK (guide_attempts >= 0),
    tone_attempts INTEGER NOT NULL DEFAULT 0 CHECK (tone_attempts >= 0),
    lease_token TEXT NOT NULL DEFAULT '',
    lease_until TIMESTAMPTZ
);

CREATE TABLE ai_daily_budgets (
    budget_date DATE PRIMARY KEY,
    attempts INTEGER NOT NULL CHECK (attempts >= 0)
);

-- Do not knowingly give a previously used seat a fresh budget on upgrade.
INSERT INTO ai_seat_budgets (seat_id, guide_attempts, tone_attempts)
SELECT u.seat_id,
       count(*) FILTER (WHERE NOT EXISTS (
           SELECT 1 FROM ai_turns t WHERE t.seat_id = u.seat_id AND t.request_id = 'tone:' || u.request_id)),
       count(*) FILTER (WHERE EXISTS (
           SELECT 1 FROM ai_turns t WHERE t.seat_id = u.seat_id AND t.request_id = 'tone:' || u.request_id))
FROM ai_usage_ledger u GROUP BY u.seat_id;

INSERT INTO ai_daily_budgets (budget_date, attempts)
SELECT (created_at AT TIME ZONE 'Asia/Shanghai')::date, count(*)
FROM ai_usage_ledger GROUP BY 1;

-- Legacy SENDING rows have no evidence to prove they were never submitted.
-- Backfill them as unknown, rather than opt them into an automatic resend.
ALTER TABLE sms_subscriptions ADD COLUMN send_started_at TIMESTAMPTZ;
UPDATE sms_subscriptions SET send_started_at = updated_at
WHERE status IN ('SENDING', 'UNKNOWN_PENDING_QUERY');

-- Correlate known results with a particular submission, not merely the subscription.
ALTER TABLE sms_delivery_logs ADD COLUMN client_msg_ref TEXT NOT NULL DEFAULT '';
CREATE INDEX idx_sms_delivery_logs_reminder_ref ON sms_delivery_logs (subscription_id, client_msg_ref, id DESC)
WHERE client_msg_ref <> '';
