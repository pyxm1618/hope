ALTER TABLE hope_bill_rows DROP CONSTRAINT IF EXISTS hope_bill_rows_event_kind_check;
ALTER TABLE hope_bill_rows ADD CONSTRAINT hope_bill_rows_event_kind_check
CHECK (event_kind IN ('PAYMENT','REFUND','SPLIT','SPLIT_RETURN','REVOKED','SPLIT_UNFREEZE','SPLIT_UNCONFIRMED'));
