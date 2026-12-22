"""The bounded startup/periodic cleanup and its minimum row-lock grants."""

from datetime import datetime, timedelta, timezone

# Only fixed schema identifiers are interpolated in cleanup_expired_rows.
# The release preflight uses this same plan rather than a subset of its tables.
CLEANUP_TARGETS = (
    ("oauth_nonces", "nonce", "expires_at"),
    ("hope_h5_sessions", "session_ref", "expires_at"),
    ("hope_high_cost_windows", "user_id,operation", "starts_at"),
)


def cleanup_expired_rows(conn, *, now: datetime, session_cutoff: datetime) -> tuple[int, ...]:
    """Production cleanup, bounded and safe for overlapping workers."""
    removed = []
    cutoffs = (now, session_cutoff, now - timedelta(days=1))
    for (table, keys, expires), cutoff in zip(CLEANUP_TARGETS, cutoffs, strict=True):
        key_tuple = f"({keys})" if "," in keys else keys
        cursor = conn.execute(
            f"DELETE FROM {table} WHERE {key_tuple} IN (SELECT {keys} FROM {table} "
            f"WHERE {expires}<%s ORDER BY {expires},{keys} LIMIT 200 FOR UPDATE SKIP LOCKED)",
            (cutoff,),
        )
        removed.append(cursor.rowcount)
    return tuple(removed)


def cleanup_worker_cycle(pg, clock) -> tuple[int, ...]:
    """Perform all three startup/periodic deletes as the actual worker role."""
    with pg.transaction("worker") as conn:
        return cleanup_expired_rows(conn, now=clock.now_utc(), session_cutoff=datetime.now(timezone.utc))
