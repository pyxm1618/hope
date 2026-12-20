CREATE TABLE hope_watch_scans (
    mchid TEXT NOT NULL,
    appid TEXT NOT NULL,
    last_scan_at TIMESTAMPTZ,
    PRIMARY KEY(mchid,appid)
);
ALTER TABLE hope_financial_watch
    ADD COLUMN resolved_at TIMESTAMPTZ,
    ADD COLUMN assigned_to TEXT,
    ADD COLUMN reviewer TEXT,
    ADD COLUMN reviewed_at TIMESTAMPTZ,
    ADD COLUMN next_step TEXT NOT NULL DEFAULT '';
UPDATE hope_financial_watch SET resolved_at=updated_at WHERE NOT present;

-- Preserve observations when moving from external intent/refund IDs to one
-- durable row per actual order and reason. Old failed splits were called stale.
CREATE TEMP TABLE hope_watch_legacy_rollup ON COMMIT DROP AS
SELECT mchid,appid,CASE WHEN signal='SPLIT_STALE' AND local_state IN ('FAILED','MANUAL_REVIEW','UNFROZEN')
                  THEN 'SPLIT_REVIEW' ELSE signal END AS reason,order_ref,
       (array_agg(id ORDER BY present DESC, last_seen_at DESC, id DESC))[1] AS keep_id,
       array_agg(id) AS source_ids,min(first_seen_at) AS first_seen_at,
       max(last_seen_at) AS last_seen_at,sum(occurrences)::integer AS occurrences
FROM hope_financial_watch
GROUP BY mchid,appid,reason,order_ref;
DELETE FROM hope_financial_watch w USING hope_watch_legacy_rollup r
WHERE w.id=ANY(r.source_ids) AND w.id<>r.keep_id;
UPDATE hope_financial_watch w SET signal=r.reason,event_key=r.order_ref,
    first_seen_at=r.first_seen_at,last_seen_at=r.last_seen_at,occurrences=r.occurrences
FROM hope_watch_legacy_rollup r WHERE w.id=r.keep_id;
