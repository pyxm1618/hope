from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import psycopg

from .clock import Clock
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
    Idempotent by dedupe_key.
    """
    row = conn.execute(
        """
        INSERT INTO background_jobs (
            job_type, dedupe_key, payload_json, status, run_after,
            attempts, max_attempts, created_at, updated_at
        )
        VALUES (%s, %s, %s::jsonb, 'PENDING', %s, 0, %s, %s, %s)
        ON CONFLICT (dedupe_key) DO UPDATE
        SET updated_at = CASE
                WHEN %s AND background_jobs.status IN ('CANCELLED', 'PAUSED') THEN EXCLUDED.updated_at
                ELSE background_jobs.updated_at
            END,
            status = CASE
                WHEN %s AND background_jobs.status IN ('CANCELLED', 'PAUSED') THEN 'PENDING'
                ELSE background_jobs.status
            END,
            run_after = CASE
                WHEN %s AND background_jobs.status IN ('CANCELLED', 'PAUSED') THEN EXCLUDED.run_after
                ELSE LEAST(background_jobs.run_after, EXCLUDED.run_after)
            END
        RETURNING id
        """,
        (
            job_type,
            dedupe_key,
            json.dumps(payload, ensure_ascii=False),
            run_after,
            max_attempts,
            now,
            now,
            reset_if_cancelled,
            reset_if_cancelled,
            reset_if_cancelled,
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
    claims due PENDING jobs or expired RUNNING leases, increments lease_version,
    commits, and releases DB connection BEFORE external network calls.
    """
    now = clock.now_utc()
    lease_until = now + timedelta(seconds=lease_seconds)
    claimed: list[ClaimedJob] = []

    with pg.transaction("worker") as conn:
        if job_types:
            rows = conn.execute(
                """
                SELECT id, job_type, dedupe_key, payload_json, attempts, max_attempts, lease_version
                FROM background_jobs
                WHERE job_type = ANY(%s)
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
                WHERE (status = 'PENDING' AND run_after <= %s)
                   OR (status = 'RUNNING' AND lease_until IS NOT NULL AND lease_until <= %s)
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


def complete_job(pg: PgDatabase, job: ClaimedJob, *, clock: Clock) -> bool:
    now = clock.now_utc()
    with pg.transaction("worker") as conn:
        cur = conn.execute(
            """
            UPDATE background_jobs
            SET status = 'SUCCEEDED',
                lease_until = NULL,
                last_error = '',
                updated_at = %s
            WHERE id = %s AND lease_version = %s AND status = 'RUNNING'
            """,
            (now, job.id, job.lease_version),
        )
        return cur.rowcount == 1


def reschedule_job(
    pg: PgDatabase,
    job: ClaimedJob,
    *,
    run_after: datetime,
    last_error: str,
    clock: Clock,
) -> bool:
    now = clock.now_utc()
    with pg.transaction("worker") as conn:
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
            (next_status, run_after, last_error[:1000], now, job.id, job.lease_version),
        )
        return cur.rowcount == 1


def fail_job(pg: PgDatabase, job: ClaimedJob, *, last_error: str, clock: Clock) -> bool:
    now = clock.now_utc()
    with pg.transaction("worker") as conn:
        cur = conn.execute(
            """
            UPDATE background_jobs
            SET status = 'FAILED',
                lease_until = NULL,
                last_error = %s,
                updated_at = %s
            WHERE id = %s AND lease_version = %s AND status = 'RUNNING'
            """,
            (last_error[:1000], now, job.id, job.lease_version),
        )
        return cur.rowcount == 1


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
        (reason[:1000], now, dedupe_key),
    )
    return cur.rowcount > 0
