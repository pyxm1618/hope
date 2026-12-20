CREATE TABLE hope_admin_access (
    id SMALLINT PRIMARY KEY CHECK (id = 1),
    enabled BOOLEAN NOT NULL
);
INSERT INTO hope_admin_access (id, enabled) VALUES (1, TRUE);

CREATE TABLE hope_admin_sessions (
    cookie_digest TEXT PRIMARY KEY,
    csrf_token TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL CHECK (expires_at > created_at)
);
CREATE INDEX idx_hope_admin_sessions_expiry ON hope_admin_sessions (expires_at);

CREATE TABLE hope_admin_login_limits (
    client_key TEXT PRIMARY KEY,
    window_started_at TIMESTAMPTZ NOT NULL,
    attempts SMALLINT NOT NULL CHECK (attempts BETWEEN 1 AND 10)
);
CREATE INDEX idx_hope_admin_login_limits_window ON hope_admin_login_limits (window_started_at);

-- Disabling the account revokes existing sessions permanently, including after re-enabling.
CREATE FUNCTION hope_revoke_admin_on_disable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.enabled AND NOT NEW.enabled THEN
        DELETE FROM hope_admin_sessions;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER trg_hope_revoke_admin_on_disable AFTER UPDATE OF enabled ON hope_admin_access
    FOR EACH ROW EXECUTE FUNCTION hope_revoke_admin_on_disable();
