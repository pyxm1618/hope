-- The former flag defaulted true on self-service activation and is not proof.
-- Preserve identities with an actual administrative verification on record.
UPDATE distributors d SET identity_verified=FALSE WHERE identity_verified AND NOT EXISTS (
 SELECT 1 FROM audit_events a WHERE a.actor_type='ADMIN' AND a.event_type='VENDOR_IDENTITY_ATTESTED'
 AND a.resource_type='DISTRIBUTOR' AND a.resource_id=d.id::text AND nullif(trim(a.reason),'') IS NOT NULL);
