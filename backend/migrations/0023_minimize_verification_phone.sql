-- Legacy verification ciphertext is not read: subscription revalidates the supplied
-- phone with its code and stores an encrypted number only for a confirmed reminder.
ALTER TABLE sms_verifications
    ALTER COLUMN phone_encrypted DROP NOT NULL,
    ALTER COLUMN phone_encrypted DROP DEFAULT;
UPDATE sms_verifications SET phone_encrypted = NULL WHERE phone_encrypted IS NOT NULL;
ALTER TABLE sms_verifications
    ADD CONSTRAINT sms_verification_no_phone_ciphertext CHECK (phone_encrypted IS NULL);
