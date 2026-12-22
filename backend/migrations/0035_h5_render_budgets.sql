CREATE TABLE hope_high_cost_windows (
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    operation TEXT NOT NULL CHECK (operation IN ('jssdk','card-render','order-status')),
    starts_at TIMESTAMPTZ NOT NULL,
    used INT NOT NULL CHECK(used BETWEEN 1 AND 60),
    PRIMARY KEY (user_id,operation)
);
