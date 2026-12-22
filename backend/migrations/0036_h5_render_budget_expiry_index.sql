-- Use the migration ledger; never silently retain a conflicting index.
-- Bound acquisition without changing later statements' release policy.
DO $$
DECLARE previous_timeout TEXT := current_setting('lock_timeout');
BEGIN
    PERFORM set_config('lock_timeout','5s',true);
    CREATE INDEX hope_high_cost_windows_expiry ON hope_high_cost_windows (starts_at);
    PERFORM set_config('lock_timeout',previous_timeout,true);
END $$;
