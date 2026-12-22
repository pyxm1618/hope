from __future__ import annotations

import logging
import os
import secrets
import signal
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from ..wechat_pay import WeChatPayGateway
from .clock import Clock
from .config import HopeSettings, load_hope_settings, validate_hope_settings
from .experiences import cleanup_expired_experience
from .http_privacy import SafeHttpFormatter
from .jobs import claim_due_jobs, complete_job, escalate_exhausted_job, reschedule_job
from .orders import expire_and_close_order_job
from .pg import PgDatabase
from .profit_sharing import execute_profit_share_job, execute_refund_job, execute_residual_unfreeze_job
from .sms import SmsReminderService

logger = logging.getLogger("hope.worker")


def _worker_backoff_seconds(attempts: int) -> int:
    schedule = [15, 30, 60, 120, 300, 600]
    return schedule[min(max(0, attempts - 1), len(schedule) - 1)]


def run_worker_cycle(
    pg: PgDatabase,
    pay_gw: WeChatPayGateway,
    sms_svc: SmsReminderService,
    cfg: HopeSettings,
    clock: Clock,
    *,
    worker_id: str = "",
    limit: int = 5,
) -> dict[str, Any]:
    """
    Fix I04:
    - Claims limit=1 job immediately before executing it (up to `limit` iterations per cycle)
      so EVERY single job receives a full fresh 60s lease!
    - When reschedule_job reports exhausted=True on an unhandled exception, escalates the
      financial record via escalate_exhausted_job so nothing is stranded in PROCESSING!
    """
    worker_id = worker_id or f"hope-{os.getpid()}"
    processed: list[dict[str, Any]] = []
    for _ in range(max(1, limit)):
        claimed = claim_due_jobs(pg, worker_id=worker_id, clock=clock, lease_seconds=60, limit=1)
        if not claimed:
            break
        job = claimed[0]
        try:
            if job.job_type == "PROFIT_SHARE":
                out = execute_profit_share_job(pg, pay_gw, cfg, clock, job)
                processed.append({"job_id": job.id, "type": job.job_type, "result": out})
            elif job.job_type == "PROFIT_SHARE_UNFREEZE":
                out = execute_residual_unfreeze_job(pg, pay_gw, clock, job)
                processed.append({"job_id": job.id, "type": job.job_type, "result": out})
            elif job.job_type == "ORDER_EXPIRE_SYNC":
                st = expire_and_close_order_job(pg, pay_gw, cfg, clock, out_trade_no=str(job.payload["out_trade_no"]))
                if st in ("NOT_YET_EXPIRED", "CLOSE_RETRY"):
                    ok, exhausted = reschedule_job(
                        pg,
                        job,
                        run_after=clock.now_utc() + timedelta(seconds=_worker_backoff_seconds(job.attempts)),
                        last_error=st,
                        clock=clock, mark_needs_escalation_on_exhaust=True,
                    )
                    if ok and exhausted:
                        escalate_exhausted_job(pg,job_id=job.id,lease_version=job.lease_version,
                            job_type=job.job_type,dedupe_key=job.dedupe_key,payload=job.payload,
                            worker_id=worker_id,clock=clock,reason="ORDER_CLOSE_NEEDS_REVIEW")
                else:
                    complete_job(pg, job, clock=clock)
                processed.append({"job_id": job.id, "type": job.job_type, "result": st})
            elif job.job_type in ("REFUND_EXECUTE", "REFUND_RECONCILE_SLOW"):
                out = execute_refund_job(pg, pay_gw, clock, job, cfg=cfg)
                processed.append({"job_id": job.id, "type": job.job_type, "result": out})
            elif job.job_type == "EXPERIENCE_DEADLINE_CLEANUP":
                out = cleanup_expired_experience(pg, clock, experience_id=int(job.payload["experience_id"]))
                complete_job(pg, job, clock=clock)
                processed.append({"job_id": job.id, "type": job.job_type, "result": out})
            else:
                logger.warning("WORKER_UNKNOWN_JOB")
                complete_job(pg, job, clock=clock)
        except Exception:
            logger.warning("WORKER_JOB_ERROR")
            # Fix I01: ONLY escalate when our lease CAS actually won (ok and exhausted)!
            ok, exhausted = reschedule_job(
                pg,
                job,
                run_after=clock.now_utc() + timedelta(seconds=_worker_backoff_seconds(job.attempts)),
                last_error="WORKER_JOB_ERROR",
                clock=clock,
                mark_needs_escalation_on_exhaust=True,
            )
            if ok and exhausted:
                escalate_exhausted_job(
                    pg,
                    job_id=job.id,
                    lease_version=job.lease_version,
                    job_type=job.job_type,
                    dedupe_key=job.dedupe_key,
                    payload=job.payload,
                    worker_id=worker_id,
                    clock=clock,
                    reason="WORKER_JOB_ERROR",
                )
            processed.append({"job_id": job.id, "type": job.job_type, "error": "WORKER_JOB_ERROR"})

    sms_results = sms_svc.dispatch_due_reminders(worker_id=worker_id, limit=limit)
    return {"jobs": processed, "sms": sms_results}


def main(*, cfg: HopeSettings | None = None, run_migrations: bool = True) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(SafeHttpFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    cfg = cfg or load_hope_settings()
    validate_hope_settings(cfg)
    if not cfg.mock_mode:
        if run_migrations or os.getenv("HOPE_LIVE_ALLOW_WORKER") != "1":
            raise RuntimeError("Use the staged release entry point for live worker")
        from .live_preflight import inspect
        from .release import planned_role, check_database
        if any(s != "OK" for s in inspect().values()):
            raise RuntimeError("Worker preflight blocked")
        check_database(cfg, migration=False, expected_role=planned_role("worker"))
    clock = Clock()
    pg = PgDatabase(cfg,clock=clock,run_migrations=run_migrations,role="worker")
    cipher = cfg.build_cipher()
    pay_gw = WeChatPayGateway(cfg.base)
    sms_svc = SmsReminderService(pg, cipher, cfg, clock)

    next_cleanup = 0.0
    stop = False

    def _handle_signal(_sig: int, _frame: Any) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    worker_id=f"hope-{os.getpid()}-{secrets.token_hex(4)}"
    logger.info("HOPE background worker started")
    try:
        while not stop:
            if time.monotonic() >= next_cleanup:
                with pg.transaction("worker") as c:
                    now=clock.now_utc()
                    for table,key in (("oauth_nonces","nonce"),("hope_h5_sessions","session_ref")):
                        # Bounded chunks; nonce retention exceeds the cookie validity.
                        cutoff = datetime.now(timezone.utc) if table=="hope_h5_sessions" else now
                        c.execute(f"""DELETE FROM {table} WHERE {key} IN (
                            SELECT {key} FROM {table} WHERE expires_at<%s
                            ORDER BY expires_at LIMIT 200 FOR UPDATE SKIP LOCKED)""", (cutoff,))
                    c.execute("""DELETE FROM hope_high_cost_windows WHERE (user_id,operation) IN
                      (SELECT user_id,operation FROM hope_high_cost_windows WHERE starts_at < %s
                       LIMIT 200 FOR UPDATE SKIP LOCKED)""",(now-timedelta(days=1),))
                next_cleanup=time.monotonic()+60
            res = run_worker_cycle(pg, pay_gw, sms_svc, cfg, clock, worker_id=worker_id)
            if not res["jobs"] and not res["sms"]:
                time.sleep(2.0)
    finally:
        pg.close()
        logger.info("HOPE background worker stopped")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        logger.error("WORKER_STOPPED_ERROR")
        raise SystemExit(1) from None
