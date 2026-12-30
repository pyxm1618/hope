-- A paid gift-only purchase has its own receipt and experience, but no buyer
-- seat and no promotion. Existing purchases keep their original seats.
ALTER TABLE orders
    ADD COLUMN gift_only BOOLEAN NOT NULL DEFAULT FALSE,
    DROP CONSTRAINT IF EXISTS orders_seat_count_check,
    ADD CONSTRAINT ck_orders_seat_count CHECK (
        CASE WHEN gift_only THEN seat_count BETWEEN 1 AND 500
             ELSE seat_count BETWEEN 2 AND 501 END
    ),
    ADD CONSTRAINT ck_orders_gift_only CHECK (
        NOT gift_only OR (
            entry_source = 'RENEWAL' AND commission_fen = 0 AND NOT profit_sharing_enabled
            AND promo_entitlement_id IS NULL AND checkout_promo_entitlement_id IS NULL
            AND distributor_id IS NULL AND distributor_openid = '' AND promo_code = ''
            AND receiver_snapshot_json = '{}'::jsonb
        )
    );
-- ck_orders_pricing_formula is identical to 500 * seat_count, even for one gift.
ALTER TABLE experiences
    DROP CONSTRAINT IF EXISTS experiences_seat_count_check,
    ADD CONSTRAINT ck_experiences_seat_count CHECK (seat_count BETWEEN 1 AND 501);

-- 0004 can retain the inline range or install a named check on upgraded DBs.
ALTER TABLE seats
    DROP CONSTRAINT IF EXISTS seats_seat_index_check,
    DROP CONSTRAINT IF EXISTS ck_seats_index_range,
    DROP CONSTRAINT ck_seats_role_invariants,
    ADD CONSTRAINT ck_seats_index_range CHECK (seat_index BETWEEN 1 AND 501),
    ADD CONSTRAINT ck_seats_role_invariants CHECK (
        (role = 'BUYER' AND seat_index = 1 AND mode = 'SELF_WRITE'
          AND status = 'CLAIMED' AND holder_user_id IS NOT NULL)
        OR role = 'COMPANION'
    );

CREATE OR REPLACE FUNCTION fn_enforce_seat_capacity() RETURNS TRIGGER AS $$
DECLARE
    capacity SMALLINT;
    buyer BIGINT;
    gifts_only BOOLEAN;
BEGIN
    SELECT e.seat_count, e.buyer_user_id, o.gift_only INTO capacity, buyer, gifts_only
    FROM experiences e JOIN orders o ON o.id=e.order_id
    WHERE e.id = NEW.experience_id;
    IF capacity IS NULL THEN
        RAISE EXCEPTION 'Experience % not found', NEW.experience_id;
    END IF;
    IF NEW.seat_index > capacity THEN
        RAISE EXCEPTION 'seat_index % exceeds experience seat_count %', NEW.seat_index, capacity;
    END IF;
    IF (NEW.role = 'BUYER') <> (NEW.seat_index = 1 AND NOT gifts_only) THEN
        RAISE EXCEPTION 'Seat role does not match original purchase';
    END IF;
    IF NEW.role = 'BUYER' AND NEW.holder_user_id IS DISTINCT FROM buyer THEN
        RAISE EXCEPTION 'BUYER seat holder must match experience buyer_user_id';
    END IF;
    IF NEW.role = 'COMPANION' AND NEW.holder_user_id = buyer THEN
        RAISE EXCEPTION 'Buyer cannot claim a companion seat';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
