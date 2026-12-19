from __future__ import annotations

import logging
import signal
import time
from datetime import timedelta
from typing import Any

from ..wechat_pay import WeChatPayGateway
from .clock import Clock
from .config import HopeSettings, load_hope_settings, validate_hope_settings
from .experiences import cleanup_expired_experience
from .jobs import claim_due_jobs, complete_job, reschedule_job
from .orders import expire_and_close_order_job
from .pg import PgDatabase
from .profit_sharing import execute_profit_share_job, execute_refund_job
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
    worker_id: str = "hope-worker-1",
    limit: int = 5,
) -> dict[str, Any]:
    """
    Execute one bounded worker cycle across all job types + due SMS reminders.
    Fix I04:
    - Bounded batch size (default 5) so 60s leases don't expire mid-batch.
    - Exponential backoff on unhandled exception / CLOSE_RETRY (never run_after=now!).
    """
    claimed = claim_due_jobs(pg, worker_id=worker_id, clock=clock, lease_seconds=60, limit=limit)
    processed: list[dict[str, Any]] = []
    for job in claimed:
        try:
            if job.job_type == "PROFIT_SHARE":
                out = execute_profit_share_job(pg, pay_gw, cfg, clock, job)
                processed.append({"job_id": job.id, "type": job.job_type, "result": out})
            elif job.job_type == "ORDER_EXPIRE_SYNC":
                st = expire_and_close_order_job(pg, pay_gw, cfg, clock, out_trade_no=str(job.payload["out_trade_no"]))
                if st in ("NOT_YET_EXPIRED", "CLOSE_RETRY"):
                    reschedule_job(
                        pg,
                        job,
                        run_after=clock.now_utc() + timedelta(seconds=_worker_backoff_seconds(job.attempts)),
                        last_error=st,
                        clock=clock,
                    )
                else:
                    complete_job(pg, job, clock=clock)
                processed.append({"job_id": job.id, "type": job.job_type, "result": st})
            elif job.job_type == "REFUND_EXECUTE":
                out = execute_refund_job(pg, pay_gw, clock, job, cfg=cfg)
                processed.append({"job_id": job.id, "type": job.job_type, "result": out})
            elif job.job_type == "EXPERIENCE_DEADLINE_CLEANUP":
                out = cleanup_expired_experience(pg, clock, experience_id=int(job.payload["experience_id"]))
                complete_job(pg, job, clock=clock)
                processed.append({"job_id": job.id, "type": job.job_type, "result": out})
            else:
                logger.warning("Unknown background job type: %s", job.job_type)
                complete_job(pg, job, clock=clock)
        except Exception as exc:
            logger.exception("Worker failed job id=%s type=%s: %s", job.id, job.job_type, exc)
            reschedule_job(
                pg,
                job,
                run_after=clock.now_utc() + timedelta(seconds=_worker_backoff_seconds(job.attempts)),
                last_error=str(exc)[:500],
                clock=clock,
            )
            processed.append({"job_id": job.id, "type": job.job_type, "error": str(exc)})

    sms_results = sms_svc.dispatch_due_reminders(worker_id=worker_id, limit=limit)
    return {"jobs": processed, "sms": sms_results}


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    cfg = load_hope_settings()
    validate_hope_settings(cfg)
    clock = Clock()
    pg = PgDatabase(cfg, clock=clock)
    cipher = cfg.build_cipher()
    pay_gw = WeChatPayGateway(cfg.base)
    sms_svc = SmsReminderService(pg, cipher, cfg, clock)

    stop = False

    def _handle_signal(_sig: int, _frame: Any) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    logger.info("HOPE background worker started")
    try:
        while not stop:
            res = run_worker_cycle(pg, pay_gw, sms_svc, cfg, clock)
            if not res["jobs"] and not res["sms"]:
                time.sleep(2.0)
    finally:
        pg.close()
        logger.info("HOPE background worker stopped")


if __name__ == "__main__":
    main()
