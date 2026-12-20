-- Raw historical text may contain private receiver/provider fields. Preserve
-- structured order/intent identifiers, HTTP status, action and all event facts.
UPDATE profit_sharing_logs SET response_body='{}' WHERE response_body<>'{}';
UPDATE background_jobs SET last_error='LEGACY_REDACTED' WHERE last_error<>'';
UPDATE profit_sharing_intents SET last_error='LEGACY_REDACTED' WHERE last_error<>'';
UPDATE refunds SET last_error='LEGACY_REDACTED' WHERE last_error<>'';
-- Previously cached reporting payloads included small-cohort usage.
DELETE FROM operational_report_snapshots;
