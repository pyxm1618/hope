-- The latest entry is the active setting. No entry means environment fallback.
CREATE TABLE ai_capacity_changes (
    revision BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    changed_at TIMESTAMPTZ NOT NULL,
    operator_id TEXT NOT NULL,
    previous_limit INTEGER NOT NULL CHECK (previous_limit >= 0),
    day_limit INTEGER NOT NULL CHECK (day_limit BETWEEN 0 AND 220000),
    used INTEGER NOT NULL CHECK (used >= 0),
    protected INTEGER NOT NULL CHECK (protected >= 0)
);
