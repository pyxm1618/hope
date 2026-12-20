ALTER TABLE profit_sharing_intents ADD COLUMN IF NOT EXISTS channel_event_at TIMESTAMPTZ;
ALTER TABLE refunds ADD COLUMN IF NOT EXISTS channel_event_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_split_channel_event_at ON profit_sharing_intents(channel_event_at) WHERE status='SUCCESS';
CREATE INDEX IF NOT EXISTS idx_refund_channel_event_at ON refunds(channel_event_at) WHERE status IN ('SUCCESS','MANUAL_COMPLETED');
ALTER TABLE refunds ADD COLUMN IF NOT EXISTS channel_customer_refund_fen INTEGER;
