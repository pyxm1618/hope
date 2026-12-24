-- Repair only historical states with positive evidence of a previously
-- completed legacy deletion or a cleanup acknowledged before its deadline.
-- A later explicit consent, in-flight send, and actual terminal result stay
-- untouched. Record the cancellation at the real repair time.
UPDATE wechat_unlock_reminders w
SET status='CANCELLED',cancelled_at=statement_timestamp(),updated_at=statement_timestamp(),
    reason='LEGACY_DELETE_CONSENT_REVOKED'
WHERE w.status='ACTIVE' AND EXISTS (
    SELECT 1 FROM deletion_requests d
    WHERE d.user_id=w.user_id AND d.scope='OWN_PRIVATE_CONTENT'
      AND d.status='COMPLETED' AND d.executed_at>w.consent_at
);

-- Requeue the exact original cleanup only when both its early success and
-- an actually uncleared target are still visible. No financial job is touched.
UPDATE background_jobs j
SET status='PENDING',run_after=e.write_deadline_at,
    attempts=GREATEST(0,LEAST(j.attempts-1,j.max_attempts-1)),
    lease_owner='',lease_until=NULL,lease_version=j.lease_version+1,
    needs_escalation=FALSE,last_error='',updated_at=statement_timestamp()
FROM experiences e
WHERE j.job_type='EXPERIENCE_DEADLINE_CLEANUP'
  AND j.dedupe_key='deadline_cleanup:'||e.id
  AND j.payload_json=jsonb_build_object('experience_id',e.id)
  AND j.status='SUCCEEDED' AND j.updated_at<e.write_deadline_at
  AND (
    EXISTS(SELECT 1 FROM wish_drafts d WHERE d.experience_id=e.id AND d.status='EDITING')
    OR EXISTS(SELECT 1 FROM seat_invites i WHERE i.experience_id=e.id AND i.status='ACTIVE')
    OR EXISTS(SELECT 1 FROM sealed_notes n WHERE n.experience_id=e.id AND n.status='PENDING_CLAIM')
    OR EXISTS(SELECT 1 FROM seats s WHERE s.experience_id=e.id AND s.status IN ('AVAILABLE','INVITED'))
    OR EXISTS(SELECT 1 FROM shared_sentences s WHERE s.experience_id=e.id AND s.status='ACTIVE')
    OR EXISTS(SELECT 1 FROM shared_responses r WHERE r.experience_id=e.id AND r.status='ACTIVE')
  );
