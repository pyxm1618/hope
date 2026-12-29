"""One predicate per all-time metric and corresponding inventory list."""

# Shared by the scan, checkout and inventory projections. The ordinary codes
# in either batch stay untouched; historical deliveries/bindings still count.
RESERVED_PILOT_SQL = """((p.inventory_batch_id=1 AND p.label='HP1-051'
    AND EXISTS (SELECT 1 FROM orders pilot WHERE pilot.promo_code=p.code
                AND pilot.pricing_version='HOPE_051_ONCE' AND pilot.channel_payment_verified))
    OR (p.inventory_batch_id=2 AND p.label='HP2-001'
    AND EXISTS (SELECT 1 FROM code_batches b WHERE b.id=p.inventory_batch_id
                AND b.request_id='stall-pilot-20261222-b'))) IS TRUE"""

def sellable_code_sql(*, snapshot: bool = False) -> str:
    """Mirror the buyer's lifecycle/receiver gates for the fixed p/d aliases.

    A no-batch historical code can sell after verified binding without a
    delivery record. New batches still require actual delivery. Historical
    reports additionally retain their existing as-of chronology.
    """
    moment = "%(asof)s" if snapshot else "%(now)s"
    delivered = f"p.delivered_at <= {moment}" if snapshot else "p.delivered_at IS NOT NULL"
    chronology = f"AND p.bound_at <= {moment}" if snapshot else ""
    return f"""(p.status = 'BOUND' AND NOT ({RESERVED_PILOT_SQL})
        AND (p.inventory_batch_id IS NULL OR {delivered})
        {chronology}
        AND p.paused_at IS NULL
        AND (p.expires_at IS NULL OR p.expires_at > {moment})
        AND d.status = 'ACTIVE' AND d.identity_verified AND d.receiver_added) IS TRUE"""


# Only a proven ordinary pause permits an already locked checkout. Notes are
# inventory edits, not a change of risk scope. Fail closed on any unexplained
# version gap. Latest event id also disambiguates upgrades in the same instant.
NORMAL_PAUSE_SQL = """(SELECT a.actor_type='ADMIN' AND a.created_at=p.paused_at
    AND a.metadata_json->>'pause_scope'='NEW_ORDERS_ONLY'
    AND a.metadata_json->>'version'=(p.inventory_version-(
        SELECT count(*) FROM audit_events n WHERE n.resource_type='PROMO_CODE'
        AND n.resource_id=p.code AND n.id>a.id AND n.actor_type='ADMIN' AND n.event_type='STALL_NOTE'
    ))::text
    FROM audit_events a WHERE a.resource_type='PROMO_CODE' AND a.resource_id=p.code
      AND a.event_type='CODE_PAUSE' ORDER BY a.id DESC LIMIT 1) IS TRUE"""


PAUSED_CODE_SQL = "(p.status <> 'DISABLED' AND p.paused_at IS NOT NULL)"

INVENTORY_FACTS = f"""
   p.delivered_at IS NOT NULL AS ever_delivered,
   p.bound_at IS NOT NULL AS ever_bound,
   {PAUSED_CODE_SQL} AS paused,
   (p.status = 'DISABLED') AS disabled,
""" + sellable_code_sql() + " AS available"


INVENTORY_SCOPE = """
    (%(batch_id)s::bigint IS NULL OR p.inventory_batch_id=%(batch_id)s)
    AND (%(batch)s::text IS NULL OR p.batch_name=%(batch)s)
    AND (%(code)s::text IS NULL OR p.code=%(code)s)
    AND (%(vendor_id)s::bigint IS NULL OR p.distributor_id=%(vendor_id)s)
"""


def inventory_totals(conn, now, *, batch_id=None, batch=None, code=None, vendor_id=None):
    """Current inventory totals, using exactly the list's applied scope."""
    return conn.execute("""WITH inventory AS (SELECT p.status, """ + INVENTORY_FACTS + """
          FROM promo_codes p LEFT JOIN distributors d ON d.id=p.distributor_id
          WHERE """ + INVENTORY_SCOPE + """)
        SELECT count(*) AS generated,
               count(*) FILTER (WHERE ever_delivered) AS delivered,
               count(*) FILTER (WHERE ever_bound) AS ever_bound,
               count(*) FILTER (WHERE paused) AS paused,
               count(*) FILTER (WHERE available) AS available,
               count(*) FILTER (WHERE status='BOUND') AS active_bound,
               count(*) FILTER (WHERE status='UNBOUND') AS unbound,
               count(*) FILTER (WHERE disabled) AS disabled FROM inventory""",
        {"now": now, "batch_id":batch_id, "batch":batch, "code":code, "vendor_id":vendor_id}).fetchone()
