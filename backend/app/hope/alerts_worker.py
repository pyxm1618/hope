"""Standalone local evidence scanner: no payment, SMS, or network client."""
import logging
import os
import time

from .bill_jobs import run_operational_alert_scan
from .clock import Clock
from .config import load_hope_settings
from .pg import PgDatabase


def main(cfg=None):
    logging.basicConfig(level=logging.INFO)
    log = logging.getLogger("hope.alerts")
    cfg, clock = cfg or load_hope_settings(), Clock()
    if not cfg.mock_mode:
        from .live_preflight import inspect
        from .release import check_database,planned_role
        if os.getenv("HOPE_LIVE_ALLOW_ALERTS")!="1" or any(s!="OK" for s in inspect().values()):
            raise RuntimeError("Use the staged alerts entry point for live scanning")
        check_database(cfg,migration=False,expected_role=planned_role("worker"))
    pg = PgDatabase(cfg,clock=clock,run_migrations=False,role="worker")
    try:
        while True:
            try:
                run_operational_alert_scan(pg,cfg,clock)
            except Exception:
                log.error("LOCAL_ALERT_SCAN_FAILED")
            time.sleep(10)
    finally:
        pg.close()


if __name__ == "__main__":
    main()
