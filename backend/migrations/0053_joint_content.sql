-- Preserve order and payout evidence. Only retired private content is in scope.
LOCK TABLE gifted_wishes, gift_claim_requests, gift_claim_confirmation_windows,
    shared_sentences, shared_responses, free_blessings IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM (
            SELECT experience_id FROM gifted_wishes
            UNION SELECT experience_id FROM shared_sentences
            UNION SELECT experience_id FROM shared_responses
            UNION SELECT experience_id FROM free_blessings
        ) refs
        LEFT JOIN experiences e ON e.id=refs.experience_id
        LEFT JOIN orders o ON o.id=e.order_id
        LEFT JOIN users u ON u.id=o.buyer_user_id
        WHERE o.product_version IS DISTINCT FROM 1
            OR (u.env_mode = 'live' AND o.payer_total_fen IS DISTINCT FROM 10)
    ) THEN
        RAISE EXCEPTION 'Unexpected content ownership, check the retirement scope before upgrading';
    END IF;
END $$;
DROP TABLE gift_claim_requests, gift_claim_confirmation_windows, gifted_wishes,
    shared_responses, shared_sentences, free_blessings;
ALTER TABLE sealed_wishes DROP COLUMN blessing_card_token;
ALTER TABLE orders ALTER COLUMN product_version SET DEFAULT 2;
