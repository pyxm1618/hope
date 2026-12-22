CREATE TABLE hope_h5_sessions (
    session_ref TEXT PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX hope_h5_sessions_expiry ON hope_h5_sessions (expires_at);
CREATE INDEX hope_h5_sessions_user ON hope_h5_sessions (user_id);
