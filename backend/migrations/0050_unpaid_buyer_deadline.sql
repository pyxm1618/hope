-- Maintenance-window migration: partial lookup only, no data changes or new grants.
CREATE INDEX idx_orders_open_deadline ON orders(buyer_user_id,order_expires_at) WHERE pay_status='UNPAID';

-- Match both the first page and keyset continuation without sorting historical rows.
CREATE INDEX idx_shared_responses_locked_page ON shared_responses(shared_sentence_id,created_at,id) WHERE status='LOCKED';

-- A fresh or uncertain original AI request must check an indexed receipt
-- identity instead of scanning every customer's historical usage.
CREATE INDEX idx_ai_usage_ledger_seat_request ON ai_usage_ledger(seat_id,request_id);
