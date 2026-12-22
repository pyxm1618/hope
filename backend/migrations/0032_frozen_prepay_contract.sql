-- Bind any idempotent re-issue to the original request, including callback and channel.
-- Older orders cannot reconstruct past deployment settings. Leave those unset.
ALTER TABLE orders ADD COLUMN prepay_contract_sha256 TEXT
    CHECK (prepay_contract_sha256 IS NULL OR prepay_contract_sha256 ~ '^[0-9a-f]{64}$');
