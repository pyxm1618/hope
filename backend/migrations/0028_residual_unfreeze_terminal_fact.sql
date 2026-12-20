-- A stable unfreeze id reserves the outbound money workflow; keep a provider
-- terminal no-movement fact independent of mutable operator/split diagnostics.
ALTER TABLE profit_sharing_intents
    ADD COLUMN unfreeze_channel_closed_at TIMESTAMPTZ,
    ADD CONSTRAINT ck_psi_unfreeze_closed_channel_evidence CHECK (
        unfreeze_channel_closed_at IS NULL OR unfreeze_out_order_no IS NOT NULL
    );
