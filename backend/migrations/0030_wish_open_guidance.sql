-- Only the writer ends a conversation. Cost reservations remain in ai_seat_budgets.
-- Existing editing drafts may have ai_finished=true. The new service ignores this
-- legacy flag, so sealed rows and in-progress drafts need no backfill.
ALTER TABLE wish_drafts
    DROP CONSTRAINT IF EXISTS wish_drafts_followup_count_check,
    DROP CONSTRAINT IF EXISTS ck_wish_followups_nonnegative,
    ADD CONSTRAINT ck_wish_followups_nonnegative CHECK (followup_count >= 0);
