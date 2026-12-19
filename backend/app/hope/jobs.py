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
) -> int:
    """
    Insert a background job inside the caller's business transaction.
    Strictly idempotent on dedupe_key:
    - Never shortens backoff run_after of an existing PENDING/RUNNING job.
    - Rejects conflicting job_type for the same dedupe_key.
    - Only resets status to PENDING if reset_if_cancelled=True and status is CANCELLED/PAUSED.
    """
    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")
    run_after_utc = require_aware_utc(run_after, name="run_after")
    now_utc = require_aware_utc(now, name="now")

    existing = conn.execute(
        "SELECT id, job_type, status FROM background_jobs WHERE dedupe_key = %s FOR UPDATE",
        (dedupe_key,),
    ).fetchone()
    if existing is not None:
        if existing["job_type"] != job_type:
            raise ValueError(
                f"Job dedupe_key={dedupe_key} already exists with job_type={existing['job_type']} != {job_type}"
            )
        if reset_if_cancelled and existing["status"] in ("CANCELLED", "PAUSED"):
            conn.execute(
                """
                UPDATE background_jobs
                SET status = 'PENDING', run_after = %s, lease_until = NULL,
                    last_error = '', updated_at = %s
                WHERE id = %s
                """,
                (run_after_utc, now_utc, existing["id"]),
            )
        return int(existing["id"])

    row = conn.execute(
        """
        INSERT INTO background_jobs (
            job_type, dedupe_key, payload_json, status, run_after,
            attempts, max_attempts, created_at, updated_at
        )
        VALUES (%s, %s, %s::jsonb, 'PENDING', %s, 0, %s, %s, %s)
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
    assert row is not None
    return int(row["id"])


def claim_due_jobs(
    pg: PgDatabase,
    *,
    job_types: list[str] | None = None,
    worker_id: str,
    clock: Clock,
    lease_seconds: int = 60,
    limit: int = 10,
) -> list[ClaimedJob]:
    """
    Short transaction using FOR UPDATE SKIP LOCKED:
    1) Transitions expired RUNNING leases whose attempts >= max_attempts to FAILED + audit alert
       (so crashed jobs can NEVER loop infinitely or stay stuck in expired RUNNING forever).
    2) Claims due PENDING jobs or expired RUNNING leases with attempts < max_attempts.
    3) Increments lease_version & commits BEFORE external network calls.
    """
    if lease_seconds <= 0:
        raise ValueError("lease_seconds must be > 0")
    if limit <= 0:
        raise ValueError("limit must be > 0")

    now = clock.now_utc()
    lease_until = now + timedelta(seconds=lease_seconds)
    claimed: list[ClaimedJob] = []

    with pg.transaction("worker") as conn:
        # Step 1: Retire expired RUNNING jobs that have exhausted max_attempts into FAILED + audit alert
        exhausted_sql = """
            SELECT id, job_type, dedupe_key, attempts, max_attempts
            FROM background_jobs
            WHERE status = 'RUNNING'
              AND lease_until IS NOT NULL AND lease_until <= %s
              AND attempts >= max_attempts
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
            conn.execute(
                """
                INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
                VALUES ('WORKER', %s, 'JOB_BUDGET_EXHAUSTED', %s, %s, 'LEASE_EXPIRED_MAX_ATTEMPTS_EXHAUSTED', %s)
                """,
                (worker_id, ex["job_type"], ex["dedupe_key"], now),
            )

        # Step 2: Claim due PENDING or expired RUNNING jobs strictly within attempts < max_attempts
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
    return claimed


def complete_job_in_tx(
    conn: psycopg.Connection[dict[str, Any]],
    job: ClaimedJob,
    *,
    now: datetime,
) -> bool:
    """Atomically complete job inside caller's business transaction guarded by lease_version."""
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
) -> bool:
    next_status = "FAILED" if job.attempts >= job.max_attempts else "PENDING"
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
    return cur.rowcount == 1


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
) -> bool:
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
