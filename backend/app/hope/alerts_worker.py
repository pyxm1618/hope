"""Standalone local evidence scanner: no payment, SMS, or network client."""
import logging
import time

from .bill_jobs import run_operational_alert_scan
from .clock import Clock
from .config import load_hope_settings
from .pg import PgDatabase


def main():
    logging.basicConfig(level=logging.INFO)
    log = logging.getLogger("hope.alerts")
    cfg, clock = load_hope_settings(), Clock()
    pg = PgDatabase(cfg, clock=clock, run_migrations=False)
    try:
        while True:
            try:
                run_operational_alert_scan(pg,cfg,clock)
            except Exception:
                log.exception("Local alert scan failed; no fund state was changed")
            time.sleep(10)
    finally:
        pg.close()


if __name__ == "__main__":
    main()
