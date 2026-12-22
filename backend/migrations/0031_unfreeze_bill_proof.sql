-- No inference/backfill from payout, boolean unfreeze flags or statement rows.
-- Two independent provider operations may settle: PS_… and UF_….
ALTER TABLE profit_sharing_intents ADD COLUMN merchant_unfreeze_proofs JSONB NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(merchant_unfreeze_proofs) = 'object');
