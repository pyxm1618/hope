from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import psycopg

from .financial_diagnostics import safe_financial_reason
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
    allow_reopen_failed: bool = False,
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
    reopenable = set()
    if reset_if_cancelled:
        reopenable.update({"CANCELLED", "PAUSED"})
    if allow_reopen_failed:
        reopenable.add("FAILED")
    if existing["status"] in reopenable:
        new_max = max(int(existing["max_attempts"]), int(existing["attempts"]) + max(1, extend_attempts_on_resume))
        conn.execute(
            """
            UPDATE background_jobs
            SET status = 'PENDING', run_after = %s, lease_until = NULL,
                max_attempts = %s, needs_escalation = FALSE, last_error = '', updated_at = %s
            WHERE id = %s
            """,
            (run_after_utc, new_max, now_utc, existing["id"]),
        )
    return int(existing["id"])


def escalate_exhausted_job(
    pg: PgDatabase,
    *,
    job_id: int,
    lease_version: int,
    job_type: str,
    dedupe_key: str,
    payload: dict[str, Any],
    worker_id: str,
    clock: Clock,
    reason: str = "JOB_BUDGET_EXHAUSTED_MANUAL_CHECK_REQUIRED",
) -> bool:
    """
    Fixes I01 & R05:
    Runs in an independent short transaction following global lock order:
      orders -> profit_sharing_intents / refunds -> background_jobs!
    - Escalates stuck PROCESSING intents to MANUAL_REVIEW.
    - Escalates stuck refunds to UNKNOWN_PENDING_QUERY AND schedules a persistent
      low-frequency REFUND_RECONCILE_SLOW job (every 6h x 28 attempts = 7 days) so
      unknown bank refunds are NEVER orphaned!
    - Checks the durable FAILED flag and exact lease version before any business mutation.
      Reopened jobs and completed business facts cannot be escalated by an old retirement.
    """
    now = clock.now_utc()
    with pg.transaction("worker") as conn:
        intent = None
        ref = None
        if job_type == "PROFIT_SHARE" and payload.get("order_id"):
            oid = int(payload["order_id"])
            conn.execute("SELECT id FROM orders WHERE id = %s FOR UPDATE", (oid,))
            intent = conn.execute(
                "SELECT id, status FROM profit_sharing_intents WHERE order_id = %s FOR UPDATE", (oid,)
            ).fetchone()
        elif job_type in ("REFUND_EXECUTE", "REFUND_RECONCILE_SLOW") and payload.get("refund_id"):
            rid = int(payload["refund_id"])
            rmeta = conn.execute("SELECT order_id FROM refunds WHERE id = %s", (rid,)).fetchone()
            if rmeta:
                conn.execute("SELECT id FROM orders WHERE id = %s FOR UPDATE", (rmeta["order_id"],))
                ref = conn.execute("SELECT * FROM refunds WHERE id = %s FOR UPDATE", (rid,)).fetchone()

        current = conn.execute(
            "SELECT * FROM background_jobs WHERE id = %s FOR UPDATE", (job_id,)
        ).fetchone()
        if (
            current is None
            or current["status"] != "FAILED"
            or not current["needs_escalation"]
            or int(current["lease_version"]) != lease_version
            or current["job_type"] != job_type
            or current["dedupe_key"] != dedupe_key
        ):
            return False

        if intent:
            conn.execute(
                """
                UPDATE profit_sharing_intents
                SET status = 'MANUAL_REVIEW',
                    last_error = %s,
                    updated_at = %s
                WHERE id = %s AND status IN ('PENDING', 'PROCESSING', 'FAILED')
                """,
                (safe_financial_reason(reason), now, intent["id"]),
            )
        elif ref and ref["status"] not in ("SUCCESS", "MANUAL_COMPLETED", "CLOSED", "SHORT_REFUND_REVIEW"):
            conn.execute(
                """
                UPDATE refunds
                SET status = 'UNKNOWN_PENDING_QUERY', last_error = %s, updated_at = %s
                WHERE id = %s AND status IN ('PENDING', 'PROCESSING', 'UNKNOWN_PENDING_QUERY')
                """,
                (safe_financial_reason(reason), now, ref["id"]),
            )
            if job_type == "REFUND_EXECUTE":
                enqueue_job(
                    conn, job_type="REFUND_RECONCILE_SLOW",
                    dedupe_key=f"refund_slow:{ref['out_refund_no']}",
                    payload={"refund_id": int(ref["id"]), "out_refund_no": ref["out_refund_no"]},
                    run_after=now + timedelta(hours=6), now=now, max_attempts=28,
                    allow_reopen_failed=True, extend_attempts_on_resume=7,
                )
            else:
                conn.execute(
                    "UPDATE refunds SET last_error = %s, updated_at = %s WHERE id = %s",
                    ("SLOW_RECONCILIATION_EXHAUSTED_MANUAL_CHECK_REQUIRED", now, ref["id"]),
                )

        conn.execute(
            """
            UPDATE background_jobs
            SET needs_escalation = FALSE, updated_at = %s
            WHERE id = %s AND lease_version = %s AND status = 'FAILED' AND needs_escalation = TRUE
            """,
            (now, job_id, lease_version),
        )
        conn.execute(
            """
            INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
            VALUES ('WORKER', %s, 'JOB_BUDGET_EXHAUSTED', %s, %s, %s, %s)
            """,
            (worker_id, job_type, dedupe_key, safe_financial_reason(reason), now),
        )
        return True


def retire_and_escalate_exhausted_jobs(
    pg: PgDatabase,
    *,
    job_types: list[str] | None = None,
    worker_id: str,
    clock: Clock,
    limit: int = 10,
) -> int:
    """
    Fix I01:
    1) Short TX 1 marks exhausted jobs FAILED + needs_escalation=TRUE and collects ANY
       previously crashed needs_escalation=TRUE rows, commits & releases background_jobs locks.
    2) Escalates each retired row in a separate TX BEFORE claiming any new job
       (so newly claimed jobs get their full 60s lease!).
    """
    now = clock.now_utc()
    to_escalate: list[tuple[int, int, str, str, dict[str, Any]]] = []

    with pg.transaction("worker") as conn:
        exhausted_sql = """
            SELECT id, lease_version, job_type, dedupe_key, payload_json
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
                    needs_escalation = TRUE,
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
            to_escalate.append((int(ex["id"]), int(ex["lease_version"]), ex["job_type"], ex["dedupe_key"], payload if isinstance(payload, dict) else {}))

        # Durable crash recovery: also pick up any previously failed rows whose escalation didn't finish!
        pending_sql = """
            SELECT id, lease_version, job_type, dedupe_key, payload_json
            FROM background_jobs
            WHERE status = 'FAILED' AND needs_escalation = TRUE
        """
        pending_params: list[Any] = []
        if job_types:
            pending_sql += " AND job_type = ANY(%s)"
            pending_params.append(job_types)
        pending_params.append(limit)
        pending_esc = conn.execute(pending_sql + " ORDER BY id ASC LIMIT %s", tuple(pending_params)).fetchall()
        seen_ids = {x[0] for x in to_escalate}
        for pe in pending_esc:
            if int(pe["id"]) not in seen_ids:
                payload = pe["payload_json"]
                if isinstance(payload, str):
                    payload = json.loads(payload)
                to_escalate.append((int(pe["id"]), int(pe["lease_version"]), pe["job_type"], pe["dedupe_key"], payload if isinstance(payload, dict) else {}))

    escalated = 0
    for jid, version, jtype, dkey, pl in to_escalate:
        escalated += int(escalate_exhausted_job(
            pg, job_id=jid, lease_version=version, job_type=jtype, dedupe_key=dkey,
            payload=pl, worker_id=worker_id, clock=clock,
        ))
    return escalated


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
    1) Retires & escalates exhausted jobs FIRST (in independent TXs).
    2) Claims due jobs with attempts < max_attempts in a fresh short TX so every claimed job
       starts with its full `lease_seconds` budget!
    """
    if lease_seconds <= 0:
        raise ValueError("lease_seconds must be > 0")
    if limit <= 0:
        raise ValueError("limit must be > 0")

    retire_and_escalate_exhausted_jobs(pg, job_types=job_types, worker_id=worker_id, clock=clock, limit=limit)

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
    cur = conn.execute(
        """
        UPDATE background_jobs
        SET status = 'SUCCEEDED',
            needs_escalation = FALSE,
            lease_until = NULL,
            last_error = '',
            updated_at = %s
        WHERE id = %s AND lease_version = %s AND status = 'RUNNING'
        """,
        (require_aware_utc(now, name="now"), job.id, job.lease_version),
    )
    return cur.rowcount == 1


def defer_experience_cleanup(pg: PgDatabase, job: ClaimedJob, *, run_after: datetime, clock: Clock) -> bool:
    """An early claim performs no cleanup and must not consume the retry budget."""
    if job.job_type != "EXPERIENCE_DEADLINE_CLEANUP":
        raise ValueError("only expiry cleanup can be deferred without counting an attempt")
    with pg.transaction("worker") as conn:
        return conn.execute("""UPDATE background_jobs
              SET status='PENDING',run_after=%s,attempts=GREATEST(0,attempts-1),
                  lease_until=NULL,lease_owner='',needs_escalation=FALSE,last_error='',updated_at=%s
              WHERE id=%s AND job_type='EXPERIENCE_DEADLINE_CLEANUP'
                AND dedupe_key=%s AND lease_version=%s AND lease_owner=%s AND status='RUNNING'""",
             (require_aware_utc(run_after,name="run_after"),clock.now_utc(),job.id,job.dedupe_key,
              job.lease_version,job.lease_owner)).rowcount==1


def reschedule_job_in_tx(
    conn: psycopg.Connection[dict[str, Any]],
    job: ClaimedJob,
    *,
    run_after: datetime,
    last_error: str,
    now: datetime,
    mark_needs_escalation_on_exhaust: bool = False,
) -> tuple[bool, bool]:
    exhausted = job.attempts >= job.max_attempts
    next_status = "FAILED" if exhausted else "PENDING"
    cur = conn.execute(
        """
        UPDATE background_jobs
        SET status = %s,
            needs_escalation = %s,
            run_after = %s,
            lease_until = NULL,
            last_error = %s,
            updated_at = %s
        WHERE id = %s AND lease_version = %s AND status = 'RUNNING'
        """,
        (
            next_status,
            bool(exhausted and mark_needs_escalation_on_exhaust),
            require_aware_utc(run_after, name="run_after"),
            safe_financial_reason(last_error),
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
            needs_escalation = FALSE,
            lease_until = NULL,
            last_error = %s,
            updated_at = %s
        WHERE id = %s AND lease_version = %s AND status = 'RUNNING'
        """,
        (safe_financial_reason(last_error), require_aware_utc(now, name="now"), job.id, job.lease_version),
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
    mark_needs_escalation_on_exhaust: bool = False,
) -> tuple[bool, bool]:
    with pg.transaction("worker") as conn:
        return reschedule_job_in_tx(
            conn,
            job,
            run_after=run_after,
            last_error=last_error,
            now=clock.now_utc(),
            mark_needs_escalation_on_exhaust=mark_needs_escalation_on_exhaust,
        )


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
        (safe_financial_reason(reason), require_aware_utc(now, name="now"), dedupe_key),
    )
    return cur.rowcount > 0
