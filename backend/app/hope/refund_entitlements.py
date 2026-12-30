"""Close unused service once a new-policy refund actually clears the order."""
from __future__ import annotations

import json


def finish_full_refund(conn, order, now):
    # Both receipt paths hold the order lock. Do not apply a new restriction to
    # orders already refunded, or approvals made under the old processing rules.
    conn.execute("UPDATE orders SET pay_status='REFUNDED',updated_at=%s WHERE id=%s", (now, order["id"]))
    row = conn.execute(
        """SELECT e.id FROM experiences e
           WHERE e.order_id=%s AND EXISTS (
             SELECT 1 FROM audit_events a JOIN refunds r
               ON r.order_id=e.order_id AND a.metadata_json->>'refund'=r.out_refund_no
             WHERE a.resource_type='ORDER' AND a.resource_id=%s
               AND a.event_type='REFUND_SCOPE_RECORDED' AND r.status IN ('SUCCESS','MANUAL_COMPLETED')
               AND a.metadata_json->>'scope'='TERMINATE_UNUSED'
           )""", (order["id"], order["out_trade_no"]),
    ).fetchone()
    if row is None:
        return
    eid = row["id"]
    # Same seat-before-invite lock order as claim and expiry. Re-read the
    # holder under lock: a friend who has already claimed keeps their rights.
    seats = conn.execute(
        "SELECT id, role, status, holder_user_id FROM seats WHERE experience_id=%s ORDER BY id FOR UPDATE",
        (eid,),
    ).fetchall()
    unused = [s["id"] for s in seats if s["role"] == "COMPANION"
              and s["holder_user_id"] is None and s["status"] in ("AVAILABLE", "INVITED")]
    if unused:
        conn.execute(
            """UPDATE seat_invites SET status='REVOKED', revoked_at=%s, updated_at=%s
               WHERE experience_id=%s AND seat_id=ANY(%s) AND status='ACTIVE'""",
            (now, now, eid, unused),
        )
        conn.execute(
            """UPDATE seats SET status='EXPIRED',updated_at=%s
               WHERE experience_id=%s AND id=ANY(%s) AND role='COMPANION'
                 AND holder_user_id IS NULL AND status IN ('AVAILABLE','INVITED')""",
            (now, eid, unused),
        )
    # The buyer seat is pre-assigned at payment. Keep it for completing
    # an existing pair. Already sealed text and received letters stay readable.
    paired = any(s["role"] == "COMPANION" and s["status"] == "CLAIMED" for s in seats)
    conn.execute(
        """INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,metadata_json,created_at)
           VALUES ('SYSTEM','refund','UNUSED_SERVICE_ENDED','EXPERIENCE',%s,%s::jsonb,%s)""",
        (str(eid), json.dumps({"unused":len(unused),"keep_pair":paired}), now),
    )


# The same receipt is used for the archive, editor and AI calls. Historical
# refunds without this receipt keep their original access.
BUYER_ENDED = """EXISTS (SELECT 1 FROM audit_events a
    WHERE a.resource_type='EXPERIENCE' AND a.resource_id=e.id::text
    AND a.event_type='UNUSED_SERVICE_ENDED' AND a.metadata_json->>'keep_pair'='false')"""
