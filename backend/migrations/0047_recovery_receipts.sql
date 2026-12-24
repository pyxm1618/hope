ALTER TABLE wechat_unlock_reminders ADD COLUMN authorization_instance uuid NOT NULL DEFAULT gen_random_uuid(),
 ADD COLUMN token_retries smallint NOT NULL DEFAULT 0 CHECK(token_retries IN (0,1));
-- Append-only observation per authorization generation; export off-instance with
-- the signed privacy receipts. Database restore alone is not latest evidence.
CREATE TABLE wechat_reminder_receipts (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,user_id bigint NOT NULL,experience_id bigint NOT NULL,
 authorization_instance uuid NOT NULL,profile text NOT NULL,scene integer,consent_at timestamptz NOT NULL,
 observed_at timestamptz NOT NULL, status text NOT NULL,msgid text, UNIQUE(authorization_instance,status));
CREATE FUNCTION hope_record_wx_reminder_receipt() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NEW.status IN ('CANCELLED','SENDING','ACCEPTED','FAILED','UNKNOWN','EXPIRED') THEN
    INSERT INTO wechat_reminder_receipts(user_id,experience_id,authorization_instance,profile,scene,consent_at,observed_at,status,msgid)
    VALUES(NEW.user_id,NEW.experience_id,NEW.authorization_instance,NEW.profile,NEW.scene,NEW.consent_at,NEW.updated_at,NEW.status,NEW.msgid)
    ON CONFLICT DO NOTHING;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER record_wechat_receipts AFTER UPDATE OF status ON wechat_unlock_reminders FOR EACH ROW EXECUTE FUNCTION hope_record_wx_reminder_receipt();
ALTER TABLE privacy_recovery_replayed DROP CONSTRAINT privacy_recovery_replayed_action_check,
 ADD CHECK(action IN ('REVOKE_INVITE','DELETE_OWN','CANCEL_SMS','WECHAT_STOP','DELETE_EXPERIENCE'));
ALTER TABLE content_reports DROP CONSTRAINT content_reports_target_type_check,
 ADD CHECK(target_type IN ('FREE_BLESSING','SEALED_NOTE','GIFTED_WISH','SHARED_RESPONSE','SHARED_SENTENCE','INVITE_CARD','OTHER'));
ALTER TABLE wechat_reminder_receipts ADD COLUMN event_id uuid NOT NULL DEFAULT gen_random_uuid() UNIQUE;
ALTER TABLE deletion_requests ADD COLUMN recovery_event_id uuid NOT NULL DEFAULT gen_random_uuid() UNIQUE;
