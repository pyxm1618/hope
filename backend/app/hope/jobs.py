from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import psycopg

from .clock import Clock, require_aware_utc
from .pg import PgDatabase


@dataclass(frozen=True)
class ClaimedJob:
    id: int
    job_type: str
    dedupe_key: str
    payload: dict[str, Any]
    attempts: int
    max_attempts: int
    lease_version: int
    lease_owner: str


def enqueue_job(
    conn: psycopg.Connection[dict[str, Any]],
    *,
    job_type: str,
    dedupe_key: str,
    payload: dict[str, Any],
    run_after: datetime,
    now: datetime,
    max_attempts: int = 12,
    reset_if_cancelled: bool = False,
    extend_attempts_on_resume: int = 0,
) -> int:
    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")
    run_after_utc = require_aware_utc(run_after, name="run_after")
    now_utc = require_aware_utc(now, name="now")

    inserted = conn.execute(
        """
        INSERT INTO background_jobs (
            job_type, dedupe_key, payload_json, status, run_after,
            attempts, max_attempts, created_at, updated_at
        )
        VALUES (%s, %s, %s::jsonb, 'PENDING', %s, 0, %s, %s, %s)
        ON CONFLICT (dedupe_key) DO NOTHING
        RETURNING id
        """,
        (
            job_type,
            dedupe_key,
            json.dumps(payload, ensure_ascii=False),
            run_after_utc,
            max_attempts,
            now_utc,
            now_utc,
        ),
    ).fetchone()
    if inserted is not None:
        return int(inserted["id"])

    existing = conn.execute(
        "SELECT id, job_type, status, attempts, max_attempts FROM background_jobs WHERE dedupe_key = %s FOR UPDATE",
        (dedupe_key,),
    ).fetchone()
    assert existing is not None
    if existing["job_type"] != job_type:
        raise ValueError(
            f"Job dedupe_key={dedupe_key} already exists with job_type={existing['job_type']} != {job_type}"
        )
    if reset_if_cancelled and existing["status"] in ("CANCELLED", "PAUSED"):
        new_max = max(int(existing["max_attempts"]), int(existing["attempts"]) + max(1, extend_attempts_on_resume))
        conn.execute(
            """
            UPDATE background_jobs
            SET status = 'PENDING', run_after = %s, lease_until = NULL,
                max_attempts = %s, last_error = '', updated_at = %s
            WHERE id = %s
            """,
            (run_after_utc, new_max, now_utc, existing["id"]),
        )
    return int(existing["id"])


def escalate_exhausted_job(
    pg: PgDatabase,
    *,
    job_type: str,
    dedupe_key: str,
    payload: dict[str, Any],
    worker_id: str,
    clock: Clock,
    reason: str = "JOB_BUDGET_EXHAUSTED_MANUAL_CHECK_REQUIRED",
) -> None:
    """
    Fix C06 & I04: Separate short transaction AFTER releasing background_jobs locks,
    following strict global lock order: orders -> profit_sharing_intents / refunds!
    Never marks unknown/in-flight external funds as verified failed — escalates to MANUAL_REVIEW / UNKNOWN_PENDING_QUERY!
    """
    now = clock.now_utc()
    with pg.transaction("worker") as conn:
        if job_type == "PROFIT_SHARE" and payload.get("order_id"):
            oid = int(payload["order_id"])
            conn.execute("SELECT id FROM orders WHERE id = %s FOR UPDATE", (oid,))
            conn.execute(
                """
                UPDATE profit_sharing_intents
                SET status = 'MANUAL_REVIEW',
                    last_error = %s,
                    updated_at = %s
                WHERE order_id = %s AND status IN ('PENDING', 'PROCESSING')
                """,
                (reason[:500], now, oid),
            )
        elif job_type == "REFUND_EXECUTE" and payload.get("refund_id"):
            rid = int(payload["refund_id"])
            rmeta = conn.execute("SELECT order_id FROM refunds WHERE id = %s", (rid,)).fetchone()
            if rmeta:
                conn.execute("SELECT id FROM orders WHERE id = %s FOR UPDATE", (rmeta["order_id"],))
                conn.execute(
                    """
                    UPDATE refunds
                    SET status = 'UNKNOWN_PENDING_QUERY',
                        last_error = %s,
                        updated_at = %s
                    WHERE id = %s AND status IN ('PENDING', 'PROCESSING')
                    """,
                    (reason[:500], now, rid),
                )
        conn.execute(
            """
            INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
            VALUES ('WORKER', %s, 'JOB_BUDGET_EXHAUSTED', %s, %s, %s, %s)
            """,
            (worker_id, job_type, dedupe_key, reason[:500], now),
        )


def claim_due_jobs(
    pg: PgDatabase,
    *,
    job_types: list[str] | None = None,
    worker_id: str,
    clock: Clock,
    lease_seconds: int = 60,
    limit: int = 5,
) -> list[ClaimedJob]:
    """
    Fix C06: NEVER touch business tables while holding background_jobs locks!
    1) Short TX 1 retires exhausted jobs on background_jobs ONLY, commits & releases locks.
    2) Escalates retired financial jobs in separate TXs following orders -> intent/refund order.
    3) Short TX 2 claims due jobs with attempts < max_attempts.
    """
    if lease_seconds <= 0:
        raise ValueError("lease_seconds must be > 0")
    if limit <= 0:
        raise ValueError("limit must be > 0")

    now = clock.now_utc()
    lease_until = now + timedelta(seconds=lease_seconds)
    exhausted_to_escalate: list[tuple[str, str, dict[str, Any]]] = []
    claimed: list[ClaimedJob] = []

    with pg.transaction("worker") as conn:
        exhausted_sql = """
            SELECT id, job_type, dedupe_key, payload_json
            FROM background_jobs
            WHERE attempts >= max_attempts
              AND (
                  status = 'PENDING'
                  OR (status = 'RUNNING' AND lease_until IS NOT NULL AND lease_until <= %s)
              )
        """
        if job_types:
            exhausted_rows = conn.execute(
                exhausted_sql + " AND job_type = ANY(%s) FOR UPDATE SKIP LOCKED LIMIT %s",
                (now, job_types, limit),
            ).fetchall()
        else:
            exhausted_rows = conn.execute(
                exhausted_sql + " FOR UPDATE SKIP LOCKED LIMIT %s",
                (now, limit),
            ).fetchall()

        for ex in exhausted_rows:
            conn.execute(
                """
                UPDATE background_jobs
                SET status = 'FAILED',
                    lease_until = NULL,
                    last_error = 'LEASE_EXPIRED_MAX_ATTEMPTS_EXHAUSTED',
                    updated_at = %s
                WHERE id = %s
                """,
                (now, ex["id"]),
            )
            payload = ex["payload_json"]
            if isinstance(payload, str):
                payload = json.loads(payload)
            exhausted_to_escalate.append((ex["job_type"], ex["dedupe_key"], payload if isinstance(payload, dict) else {}))

        if job_types:
            rows = conn.execute(
                """
                SELECT id, job_type, dedupe_key, payload_json, attempts, max_attempts, lease_version
                FROM background_jobs
                WHERE job_type = ANY(%s)
                  AND attempts < max_attempts
                  AND (
                      (status = 'PENDING' AND run_after <= %s)
                      OR (status = 'RUNNING' AND lease_until IS NOT NULL AND lease_until <= %s)
                  )
                ORDER BY run_after ASC, id ASC
                FOR UPDATE SKIP LOCKED
                LIMIT %s
                """,
                (job_types, now, now, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, job_type, dedupe_key, payload_json, attempts, max_attempts, lease_version
                FROM background_jobs
                WHERE attempts < max_attempts
                  AND (
                      (status = 'PENDING' AND run_after <= %s)
                      OR (status = 'RUNNING' AND lease_until IS NOT NULL AND lease_until <= %s)
                  )
                ORDER BY run_after ASC, id ASC
                FOR UPDATE SKIP LOCKED
                LIMIT %s
                """,
                (now, now, limit),
            ).fetchall()

        for row in rows:
            new_version = int(row["lease_version"]) + 1
            new_attempts = int(row["attempts"]) + 1
            conn.execute(
                """
                UPDATE background_jobs
                SET status = 'RUNNING',
                    attempts = %s,
                    lease_owner = %s,
                    lease_until = %s,
                    lease_version = %s,
                    updated_at = %s
                WHERE id = %s AND lease_version = %s
                """,
                (new_attempts, worker_id, lease_until, new_version, now, row["id"], row["lease_version"]),
            )
            payload = row["payload_json"]
            if isinstance(payload, str):
                payload = json.loads(payload)
            claimed.append(
                ClaimedJob(
                    id=int(row["id"]),
                    job_type=row["job_type"],
                    dedupe_key=row["dedupe_key"],
                    payload=payload if isinstance(payload, dict) else {},
                    attempts=new_attempts,
                    max_attempts=int(row["max_attempts"]),
                    lease_version=new_version,
                    lease_owner=worker_id,
                )
            )

    # Escalate retired jobs OUTSIDE background_jobs lock!
    for jtype, dkey, pl in exhausted_to_escalate:
        escalate_exhausted_job(pg, job_type=jtype, dedupe_key=dkey, payload=pl, worker_id=worker_id, clock=clock)

    return claimed


def complete_job_in_tx(
    conn: psycopg.Connection[dict[str, Any]],
    job: ClaimedJob,
    *,
    now: datetime,
) -> bool:
    cur = conn.execute(
        """
        UPDATE background_jobs
        SET status = 'SUCCEEDED',
            lease_until = NULL,
            last_error = '',
            updated_at = %s
        WHERE id = %s AND lease_version = %s AND status = 'RUNNING'
        """,
        (require_aware_utc(now, name="now"), job.id, job.lease_version),
    )
    return cur.rowcount == 1


def reschedule_job_in_tx(
    conn: psycopg.Connection[dict[str, Any]],
    job: ClaimedJob,
    *,
    run_after: datetime,
    last_error: str,
    now: datetime,
) -> tuple[bool, bool]:
    exhausted = job.attempts >= job.max_attempts
    next_status = "FAILED" if exhausted else "PENDING"
    cur = conn.execute(
        """
        UPDATE background_jobs
        SET status = %s,
            run_after = %s,
            lease_until = NULL,
            last_error = %s,
            updated_at = %s
        WHERE id = %s AND lease_version = %s AND status = 'RUNNING'
        """,
        (
            next_status,
            require_aware_utc(run_after, name="run_after"),
            last_error[:1000],
            require_aware_utc(now, name="now"),
            job.id,
            job.lease_version,
        ),
    )
    return cur.rowcount == 1, exhausted


def fail_job_in_tx(
    conn: psycopg.Connection[dict[str, Any]],
    job: ClaimedJob,
    *,
    last_error: str,
    now: datetime,
) -> bool:
    cur = conn.execute(
        """
        UPDATE background_jobs
        SET status = 'FAILED',
            lease_until = NULL,
            last_error = %s,
            updated_at = %s
        WHERE id = %s AND lease_version = %s AND status = 'RUNNING'
        """,
        (last_error[:1000], require_aware_utc(now, name="now"), job.id, job.lease_version),
    )
    return cur.rowcount == 1


def complete_job(pg: PgDatabase, job: ClaimedJob, *, clock: Clock) -> bool:
    with pg.transaction("worker") as conn:
        return complete_job_in_tx(conn, job, now=clock.now_utc())


def reschedule_job(
    pg: PgDatabase,
    job: ClaimedJob,
    *,
    run_after: datetime,
    last_error: str,
    clock: Clock,
) -> tuple[bool, bool]:
    """Returns (updated_ok, exhausted) so worker can escalate financial state if budget exhausted!"""
    with pg.transaction("worker") as conn:
        return reschedule_job_in_tx(conn, job, run_after=run_after, last_error=last_error, now=clock.now_utc())


def fail_job(pg: PgDatabase, job: ClaimedJob, *, last_error: str, clock: Clock) -> bool:
    with pg.transaction("worker") as conn:
        return fail_job_in_tx(conn, job, last_error=last_error, now=clock.now_utc())


def pause_job_by_dedupe_key(
    conn: psycopg.Connection[dict[str, Any]],
    *,
    dedupe_key: str,
    reason: str,
    now: datetime,
) -> bool:
    cur = conn.execute(
        """
        UPDATE background_jobs
        SET status = 'PAUSED',
            lease_until = NULL,
            last_error = %s,
            updated_at = %s
        WHERE dedupe_key = %s AND status IN ('PENDING', 'RUNNING')
        """,
        (reason[:1000], require_aware_utc(now, name="now"), dedupe_key),
    )
    return cur.rowcount > 0
