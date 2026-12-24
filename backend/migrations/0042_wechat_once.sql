-- One stable scene per user and experience. Only digests of ephemeral browser state.
CREATE TABLE wechat_once_requests (
    user_id bigint NOT NULL REFERENCES users(id),
    experience_id bigint NOT NULL REFERENCES experiences(id),
    scene integer NOT NULL CHECK (scene BETWEEN 0 AND 10000),
    profile text NOT NULL,
    session_hash text NOT NULL,
    reserved_hash text UNIQUE,
    expires_at timestamptz NOT NULL,
    result_hash text UNIQUE,
    result text CHECK (result IN ('CONFIRMED', 'DECLINED')),
    PRIMARY KEY (user_id,experience_id),
    UNIQUE(user_id,scene),
    UNIQUE(user_id,experience_id,scene)
);
-- 0041's first table-level check ties ordinary template acceptance to msgid.
-- The one-time endpoint instead acknowledges with errcode=0 and errmsg=ok.
ALTER TABLE wechat_unlock_reminders
    ADD COLUMN scene integer,
    ADD FOREIGN KEY (user_id,experience_id,scene)
        REFERENCES wechat_once_requests(user_id,experience_id,scene),
    DROP CONSTRAINT wechat_unlock_reminders_check,
    ADD CONSTRAINT wechat_acceptance_evidence
        CHECK ((status='ACCEPTED' AND scene IS NULL) = (msgid IS NOT NULL));
