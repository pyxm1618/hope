-- NULL keeps the original order deadline for purchases made before the switch.
ALTER TABLE experiences ADD COLUMN claim_write_days smallint
    CHECK (claim_write_days = 7);
ALTER TABLE seats ADD COLUMN write_deadline_at timestamptz,
    ADD CONSTRAINT ck_claim_write_deadline CHECK (
        write_deadline_at IS NULL OR
        (role='COMPANION' AND claimed_at IS NOT NULL AND write_deadline_at = claimed_at + interval '168 hours')
    );
