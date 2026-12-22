"""One predicate per all-time metric and corresponding inventory list."""

# Both queries use promo_codes p and distributors d. The effective time is
# the server's current clock, not the report-period selection.
INVENTORY_FACTS = """
   p.delivered_at IS NOT NULL AS ever_delivered,
   p.bound_at IS NOT NULL AS ever_bound,
   (p.status <> 'DISABLED' AND p.paused_at IS NOT NULL) AS paused,
   (p.status = 'DISABLED') AS disabled,
   (p.status = 'BOUND' AND (p.inventory_batch_id IS NULL OR p.delivered_at IS NOT NULL)
    AND p.paused_at IS NULL
    AND (p.expires_at IS NULL OR p.expires_at > %(now)s)
    AND d.status = 'ACTIVE' AND d.identity_verified AND d.receiver_added) IS TRUE AS available
"""


def inventory_totals(conn, now):
    """All-time counts. The same facts select rows in the inventory list."""
    return conn.execute("""WITH inventory AS (SELECT p.status, """ + INVENTORY_FACTS + """
          FROM promo_codes p LEFT JOIN distributors d ON d.id=p.distributor_id)
        SELECT count(*) AS generated,
               count(*) FILTER (WHERE ever_delivered) AS delivered,
               count(*) FILTER (WHERE ever_bound) AS ever_bound,
               count(*) FILTER (WHERE paused) AS paused,
               count(*) FILTER (WHERE available) AS available,
               count(*) FILTER (WHERE status='BOUND') AS active_bound,
               count(*) FILTER (WHERE status='UNBOUND') AS unbound,
               count(*) FILTER (WHERE disabled) AS disabled FROM inventory""", {"now": now}).fetchone()
