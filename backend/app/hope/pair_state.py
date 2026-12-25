"""Shared read-only boundary for a claimed V2 joint wish."""

# A missing note, a revoked invitation, a legacy gift or a bound letter is not
# evidence that the holder can no longer write. Use the same positive tombstone
# for both admission budgeting and the editor's PAIR_UNAVAILABLE decision.
UNAVAILABLE_PAIRS_SQL = """
    SELECT i.seat_id, i.claimed_by_user_id
    FROM seat_invites i
    JOIN sealed_notes n ON n.attached_invite_id=i.id AND n.sender_user_id=i.sender_user_id
    JOIN experiences e ON e.id=i.experience_id
    JOIN orders o ON o.id=e.order_id
    WHERE o.product_version=2 AND i.status='CLAIMED'
      AND n.status='UNDELIVERED_VOID' AND n.void_reason='OWNER_DELETED'
      AND NOT EXISTS (SELECT 1 FROM sealed_wishes w WHERE w.seat_id=i.seat_id)
"""
