-- Authorized archival, read-only. -XqAt -v since=... -v through=... ; JSONL.
BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
WITH receipts AS (
 SELECT r.observed_at AS ts,r.id AS seq,jsonb_strip_nulls(jsonb_build_object(
   'action','WECHAT_STOP','event_id',r.event_id,'confirmed_at',r.observed_at,
   'user_id',r.user_id,'user_created_at',u.created_at,'target_id',r.experience_id,
   'target_created_at',e.created_at,'wx_grant',r.authorization_instance,
   'wx_consent',r.consent_at,'wx_profile',r.profile,'wx_result',r.status,
   'wx_scene',r.scene,'wx_msgid',r.msgid)) AS item
 FROM wechat_reminder_receipts r JOIN users u ON u.id=r.user_id JOIN experiences e ON e.id=r.experience_id
 WHERE r.observed_at>:'since'::timestamptz AND r.observed_at<=:'through'::timestamptz
 UNION ALL
 SELECT d.executed_at,d.id,jsonb_build_object(
   'action','DELETE_EXPERIENCE','event_id',d.recovery_event_id,'confirmed_at',d.executed_at,
   'user_id',d.user_id,'user_created_at',u.created_at,'target_id',d.experience_id,
   'target_created_at',e.created_at,'request_created_at',d.created_at,'deletion_receipt',d.request_no)
 FROM deletion_requests d JOIN users u ON u.id=d.user_id JOIN experiences e ON e.id=d.experience_id
 WHERE d.scope='EXPERIENCE_PRIVATE_CONTENT' AND d.status='COMPLETED'
 AND d.executed_at>:'since'::timestamptz AND d.executed_at<=:'through'::timestamptz
) SELECT item FROM receipts ORDER BY ts,seq;
COMMIT;
