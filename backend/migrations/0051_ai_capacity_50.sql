-- Keep every historical cap in attempts. Do not increase the approved daily spend on upgrade.
ALTER TABLE ai_capacity_changes
    DROP CONSTRAINT ai_capacity_changes_day_limit_check,
    ADD CONSTRAINT ai_capacity_changes_day_limit_check CHECK (day_limit BETWEEN 0 AND 520000);
