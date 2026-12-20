-- Do not wait behind live traffic indefinitely. Normal migration is transactional;
-- see Docs/database-upgrade-0026.md for staging/optional concurrent preparation.
SET LOCAL lock_timeout = '5s';

CREATE INDEX IF NOT EXISTS idx_orders_vendor_paid ON orders(distributor_id, paid_at DESC);
CREATE INDEX IF NOT EXISTS idx_orders_promo_code ON orders(promo_code);
CREATE INDEX IF NOT EXISTS idx_entitlements_code_created ON promo_entitlements(promo_code_id, created_at);
CREATE INDEX IF NOT EXISTS idx_promo_codes_vendor ON promo_codes(distributor_id);
CREATE INDEX IF NOT EXISTS idx_support_cases_appeal ON support_cases(appeal_no);
CREATE INDEX IF NOT EXISTS idx_audit_events_resource ON audit_events(resource_type, resource_id, id DESC);

-- Snapshot payloads are disposable. Give admins and vendors separate pools and
-- enforce per-principal quotas even when two repeatable-read transactions race.
TRUNCATE operational_report_snapshots;
ALTER TABLE operational_report_snapshots ADD COLUMN principal_slot SMALLINT NOT NULL
    CHECK (principal_slot BETWEEN 1 AND 16);
ALTER TABLE operational_report_snapshots ADD CONSTRAINT uq_report_snapshot_principal_slot
    UNIQUE (requester, principal_slot);
ALTER TABLE operational_report_snapshots ADD CONSTRAINT ck_report_snapshot_role_pool
    CHECK ((requester LIKE 'admin:%' AND slot BETWEEN 1 AND 32)
        OR (requester LIKE 'vendor:%' AND slot BETWEEN 33 AND 96 AND principal_slot <= 4));

CREATE INDEX IF NOT EXISTS idx_free_blessings_author_time ON free_blessings(author_user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_free_blessings_wish_author ON free_blessings(sealed_wish_id, author_user_id);
CREATE INDEX IF NOT EXISTS idx_gift_claims_applicant_time ON gift_claim_requests(applicant_user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_content_reports_reporter_time ON content_reports(reporter_user_id, created_at);

-- Only identical, validated, ordinary local constraints qualify. Keep the
-- index backing any FK; if more than one equivalent index has FKs, keep both.
-- Never CASCADE or silently rebind an FK on a custom/legacy production schema.
DO $cleanup$
DECLARE candidate RECORD;
BEGIN
    FOR candidate IN
        WITH eligible AS (
            SELECT c.*, EXISTS (
                SELECT 1 FROM pg_constraint fk
                WHERE fk.contype = 'f' AND fk.conindid = c.conindid
            ) AS referenced
            FROM pg_constraint c
            WHERE c.connamespace = current_schema()::regnamespace
              AND c.contype IN ('u','f','c') AND c.convalidated
              AND c.conparentid = 0 AND c.coninhcount = 0 AND c.conislocal
        ), ranked AS (
            SELECT *, row_number() OVER (
                PARTITION BY conrelid, contype, pg_get_constraintdef(oid), condeferrable,
                             condeferred, connoinherit, confrelid, conkey, confkey,
                             conpfeqop, conppeqop, conffeqop, confdelsetcols
                ORDER BY (contype = 'u' AND referenced) DESC, oid
            ) AS n FROM eligible
        )
        SELECT conrelid, conname FROM ranked
        WHERE n > 1 AND NOT (contype = 'u' AND referenced)
        ORDER BY CASE contype WHEN 'u' THEN 1 ELSE 0 END, conrelid, conname
    LOOP
        EXECUTE format('ALTER TABLE %s DROP CONSTRAINT %I RESTRICT',
                       candidate.conrelid::regclass, candidate.conname);
    END LOOP;
END
$cleanup$;
