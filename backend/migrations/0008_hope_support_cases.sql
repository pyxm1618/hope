ALTER TABLE orders ADD COLUMN IF NOT EXISTS vendor_case_ref UUID NOT NULL DEFAULT gen_random_uuid();
CREATE UNIQUE INDEX IF NOT EXISTS orders_vendor_case_ref_idx ON orders(vendor_case_ref);

CREATE TABLE IF NOT EXISTS support_cases (
 id BIGSERIAL PRIMARY KEY,
 case_no TEXT NOT NULL UNIQUE,
 order_id BIGINT NOT NULL REFERENCES orders(id),
 author_user_id BIGINT NOT NULL REFERENCES users(id),
 author_role TEXT NOT NULL CHECK (author_role IN ('BUYER','VENDOR')),
 reason TEXT NOT NULL,
 appeal_no TEXT REFERENCES after_sales_appeals(appeal_no),
 status TEXT NOT NULL CHECK (status IN ('SUBMITTED','IN_REVIEW','WAITING_EXTERNAL','CLOSED')),
 assigned_to TEXT,
 created_at TIMESTAMPTZ NOT NULL,
 updated_at TIMESTAMPTZ NOT NULL,
 closed_at TIMESTAMPTZ,
 UNIQUE (order_id, author_role, reason),
 CHECK (author_role = 'BUYER' OR appeal_no IS NULL)
);
CREATE INDEX IF NOT EXISTS support_cases_queue_idx ON support_cases (status, assigned_to, updated_at DESC);
CREATE TABLE IF NOT EXISTS support_case_entries (
 id BIGSERIAL PRIMARY KEY,
 case_id BIGINT NOT NULL REFERENCES support_cases(id),
 actor_role TEXT NOT NULL CHECK(actor_role IN ('BUYER','VENDOR','ADMIN')),
 actor_ref TEXT NOT NULL,
 visibility TEXT NOT NULL CHECK(visibility IN ('PUBLIC','INTERNAL')),
 kind TEXT NOT NULL CHECK(kind IN ('MESSAGE','STATUS','ASSIGNED')),
 body TEXT NOT NULL,
 created_at TIMESTAMPTZ NOT NULL,
 CHECK (visibility='PUBLIC' OR actor_role='ADMIN')
);
CREATE INDEX IF NOT EXISTS support_entries_case_idx ON support_case_entries(case_id, id);
