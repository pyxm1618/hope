-- An acknowledgement is a statement by the buyer, never proof of an album write.
ALTER TABLE orders ADD COLUMN return_entry_confirmed_at TIMESTAMPTZ;
ALTER TABLE seats ADD COLUMN invitation_draft_encrypted TEXT NOT NULL DEFAULT '',
                  ADD COLUMN invitation_draft_revision BIGINT NOT NULL DEFAULT 0;
ALTER TABLE wish_drafts ADD COLUMN unsent_encrypted TEXT NOT NULL DEFAULT '',
                        ADD COLUMN unsent_revision BIGINT NOT NULL DEFAULT 0;
