-- A reply is private to the seat holder until the joint seal transaction commits.
ALTER TABLE wish_drafts
    ADD COLUMN reply_encrypted text NOT NULL DEFAULT '',
    ADD COLUMN reply_version integer NOT NULL DEFAULT 0 CHECK (reply_version >= 0);
ALTER TABLE sealed_notes ADD COLUMN first_read_at timestamptz;
ALTER TABLE sealed_wishes ALTER COLUMN blessing_card_token DROP NOT NULL;
ALTER TABLE deletion_requests ADD COLUMN experience_id bigint REFERENCES experiences(id);
CREATE UNIQUE INDEX pending_experience_deletion ON deletion_requests(user_id, experience_id)
    WHERE status='PENDING' AND experience_id IS NOT NULL;
