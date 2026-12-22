"""Standalone local evidence scanner: no payment, SMS, or network client."""
import logging
import os
import signal
from threading import Event

from .bill_jobs import run_operational_alert_scan
from .clock import Clock
from .config import load_hope_settings
from .pg import PgDatabase
from .http_privacy import SafeHttpFormatter


def main(cfg=None):
    handler=logging.StreamHandler();handler.setFormatter(SafeHttpFormatter())
    logging.basicConfig(level=logging.INFO,handlers=[handler],force=True)
    log = logging.getLogger("hope.alerts")
    cfg, clock = cfg or load_hope_settings(), Clock()
    if not cfg.mock_mode:
        from .live_preflight import inspect
        from .release import check_database,planned_role
        if os.getenv("HOPE_LIVE_ALLOW_ALERTS")!="1" or any(s!="OK" for s in inspect().values()):
            raise RuntimeError("Use the staged alerts entry point for live scanning")
        check_database(cfg,migration=False,expected_role=planned_role("worker"),runtime_profile="alerts")
    stop=Event()
    if __name__ == "__main__" or not cfg.mock_mode:
        def shutdown(_signum,_frame):
            stop.set()
        signal.signal(signal.SIGINT,shutdown)
        signal.signal(signal.SIGTERM,shutdown)
    pg = PgDatabase(cfg,clock=clock,run_migrations=False,role="alerts")
    try:
        while not stop.is_set():
            try:
                run_operational_alert_scan(pg,cfg,clock)
            except Exception:
                log.error("LOCAL_ALERT_SCAN_FAILED")
            stop.wait(10)
    finally:
        pg.close()


if __name__ == "__main__":
    main()
