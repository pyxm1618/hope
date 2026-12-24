-- 0008 only allowed buyer and vendor messages, with one case per role/reason.
-- Preserve that invariant for both roles and isolate each invited holder's case.
CREATE UNIQUE INDEX support_cases_original_roles
    ON support_cases(order_id,author_role,reason) WHERE author_role IN ('BUYER','VENDOR');
CREATE UNIQUE INDEX support_cases_companion
    ON support_cases(order_id,author_user_id,reason) WHERE author_role='COMPANION';
ALTER TABLE support_cases
    DROP CONSTRAINT support_cases_order_id_author_role_reason_key,
    DROP CONSTRAINT support_cases_author_role_check,
    ADD CONSTRAINT support_cases_author_role_check CHECK (
        author_role IN ('BUYER','VENDOR') OR
        (author_role='COMPANION' AND reason='EXPERIENCE_HELP' AND appeal_no IS NULL));
ALTER TABLE support_case_entries
    DROP CONSTRAINT support_case_entries_actor_role_check,
    ADD CONSTRAINT support_case_entries_actor_role_check
        CHECK (actor_role IN ('BUYER','VENDOR','COMPANION','ADMIN'));
