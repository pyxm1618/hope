from __future__ import annotations

import logging
import os
import secrets
import signal
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import time
from datetime import datetime, timedelta
from typing import Any

import psycopg
from psycopg_pool import PoolTimeout

from ..wechat_pay import WeChatPayGateway
from .clock import Clock
from .config import HopeSettings, load_hope_settings, validate_hope_settings
from .experiences import cleanup_expired_experience
from .http_privacy import SafeHttpFormatter
from .jobs import claim_due_jobs, complete_job, defer_experience_cleanup, escalate_exhausted_job, reschedule_job
from .orders import expire_and_close_order_job
from .pg import PgDatabase
from .profit_sharing import execute_profit_share_job, execute_refund_job, execute_residual_unfreeze_job
from .sms import SmsReminderService
from .worker_cleanup import cleanup_worker_cycle
from .wechat_reminder import WechatReminders

logger = logging.getLogger("hope.worker")


def _worker_backoff_seconds(attempts: int) -> int:
    schedule = [15, 30, 60, 120, 300, 600]
    return schedule[min(max(0, attempts - 1), len(schedule) - 1)]


def _transient_database_error(exc):
    state=getattr(exc,"sqlstate",None)
    return isinstance(exc,PoolTimeout) or isinstance(exc,psycopg.OperationalError) and (
        state is None or state.startswith("08") or state in {"57P01","57P02","57P03"})


def _return_interrupted_job(pg,job,clock):
    # Compare-and-set: a different worker or completed result always wins.
    check=clock.now_utc()
    with pg.transaction("worker") as conn:
        conn.execute("""UPDATE background_jobs SET status='PENDING',run_after=%s,
            payload_json=CASE WHEN job_type='PROFIT_SHARE' THEN
              payload_json||'{"reconcile_dispatched_hold":true}'::jsonb ELSE payload_json END,
            attempts=GREATEST(0,attempts-1),lease_until=NULL,lease_owner='',updated_at=%s
            WHERE id=%s AND status='RUNNING' AND lease_version=%s AND lease_owner=%s""",
            (check+timedelta(seconds=30),check,job.id,job.lease_version,job.lease_owner))


def run_worker_cycle(
    pg: PgDatabase,
    pay_gw: WeChatPayGateway,
    sms_svc: SmsReminderService,
    cfg: HopeSettings,
    clock: Clock,
    *,
    worker_id: str = "",
    limit: int = 5,
    include_sms: bool = True,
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
                eid = int(job.payload["experience_id"])
                sid = job.payload.get("seat_id")
                if sid is not None and (type(sid) is not int or sid <= 0 or job.dedupe_key != f"deadline_cleanup:{eid}:seat:{sid}"):
                    raise ValueError("Invalid recipient cleanup identity")
                out = cleanup_expired_experience(pg, clock, experience_id=eid, seat_id=sid)
                if "retry_at" in out:
                    run_after=out["retry_at"]
                    assert isinstance(run_after,datetime)
                    defer_experience_cleanup(pg,job,run_after=run_after,clock=clock)
                    out={"deferred_until":run_after.isoformat()}
                else:
                    complete_job(pg, job, clock=clock)
                processed.append({"job_id": job.id, "type": job.job_type, "result": out})
            else:
                logger.warning("WORKER_UNKNOWN_JOB")
                complete_job(pg, job, clock=clock)
        except Exception as exc:
            if _transient_database_error(exc):
                # Do not charge a domain retry for infrastructure. Only this
                # lease may be returned; never undo an already settled job.
                # Mark split recovery query-only when a dispatch may have occurred.
                try:
                    _return_interrupted_job(pg,job,clock)
                except (psycopg.OperationalError,PoolTimeout) as unavailable:
                    if not _transient_database_error(unavailable):
                        raise
                    # Database is still offline. Carry only the immutable lease
                    # identity into the existing bounded reconnect loop.
                    unavailable.hope_interrupted_job=job
                    raise
                raise  # outer loop applies bounded backoff, not the business retry policy
            logger.warning("WORKER_JOB_ERROR",extra={"hope_job_id":job.id, "hope_job_type":job.job_type})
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

    sms_results = sms_svc.dispatch_due_reminders(worker_id=worker_id, limit=limit) if include_sms else []
    return {"jobs": processed, "sms": sms_results}


def run_background_lanes(pg,pay_gw,sms_svc,cfg,clock,*,worker_id,stop,cleanup=lambda:None):
    """One bounded SMS task at a time, without blocking subsequent financial polls."""
    future=None
    next_sms=0.0
    next_cleanup=0.0
    cleanup_errors=poll_errors=0
    interrupted=None
    with ThreadPoolExecutor(max_workers=1,thread_name_prefix="hope-reminder") as lane:
        while not stop.is_set():
            if time.monotonic()>=next_cleanup:
                try:
                    cleanup()
                    cleanup_errors=0
                except (psycopg.OperationalError,PoolTimeout):
                    cleanup_errors+=1
                    next_cleanup=time.monotonic()+min(60,2**min(6,cleanup_errors))
                    logger.warning("WORKER_CLEANUP_RETRY")
            if future is not None and future.done():
                try:
                    future.result()
                except Exception:
                    logger.warning("WORKER_SMS_ERROR")
                future=None
                next_sms=time.monotonic()+2
            if future is None and not stop.is_set() and time.monotonic()>=next_sms:
                future=lane.submit(sms_svc.dispatch_due_reminders,worker_id=worker_id+"-sms",limit=1)
            try:
                if interrupted is not None:
                    _return_interrupted_job(pg,interrupted,clock)
                    interrupted=None
                res=run_worker_cycle(pg,pay_gw,sms_svc,cfg,clock,worker_id=worker_id,include_sms=False)
                if poll_errors:
                    logger.info("WORKER_DB_RECOVERED")
                poll_errors=0
            except (psycopg.OperationalError,PoolTimeout) as exc:
                if not _transient_database_error(exc):
                    raise
                interrupted=getattr(exc,"hope_interrupted_job",interrupted)
                poll_errors+=1
                logger.warning("WORKER_DATABASE_RETRY")
                stop.wait(min(60.,2.**min(poll_errors,6)))
                continue
            if not res["jobs"]:
                stop.wait(2.0)


def run_wechat_reminders(service, stop):
    next_check = 0.0
    while not stop.is_set():
        try:
            if time.monotonic() >= next_check:
                service.heartbeat()
                next_check = time.monotonic() + 60
            if not service.dispatch_one():
                stop.wait(5)
        except Exception:
            # Never include upstream URLs or SQL parameters in logs. A committed
            # SENDING claim will be quarantined, never re-submitted.
            logger.warning("WX_UNLOCK_WORKER_UNAVAILABLE")
            stop.wait(30)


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
    stop = Event()

    def _handle_signal(_sig: int, _frame: Any) -> None:
        stop.set()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    worker_id=f"hope-{os.getpid()}-{secrets.token_hex(4)}"
    logger.info("HOPE background worker started")
    def cleanup():
        nonlocal next_cleanup
        if time.monotonic() >= next_cleanup:
            cleanup_worker_cycle(pg,clock)
            next_cleanup=time.monotonic()+60
    reminders = WechatReminders(pg, cfg, clock)
    try:
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="hope-wechat-reminder") as lane:
            if reminders.provider:
                lane.submit(run_wechat_reminders, reminders, stop)
            try:
                run_background_lanes(pg,pay_gw,sms_svc,cfg,clock,worker_id=worker_id,stop=stop,cleanup=cleanup)
            finally:
                stop.set()
    finally:
        pg.close()
        logger.info("HOPE background worker stopped")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        logger.error("WORKER_STOPPED_ERROR")
        raise SystemExit(1) from None
