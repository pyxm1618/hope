"""One predicate per all-time metric and corresponding inventory list."""

# Both queries use promo_codes p and distributors d. The effective time is
# the server's current clock, not the report-period selection.
INVENTORY_FACTS = """
   p.delivered_at IS NOT NULL AS ever_delivered,
   p.bound_at IS NOT NULL AS ever_bound,
   (p.status <> 'DISABLED' AND p.paused_at IS NOT NULL) AS paused,
   (p.status = 'DISABLED') AS disabled,
   (p.status = 'BOUND' AND p.delivered_at IS NOT NULL AND p.paused_at IS NULL
    AND (p.expires_at IS NULL OR p.expires_at > %(now)s)
    AND d.status = 'ACTIVE' AND d.identity_verified AND d.receiver_added) IS TRUE AS available
"""
