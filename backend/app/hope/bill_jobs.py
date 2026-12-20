"""Once-daily financial checks; call as a separate read/metadata-only job, not a payment task."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Mapping

from .bill_reconcile import BillError, _audit, _checked, _persist_parsed_bill, parse_bill
from .clock import Clock
from .config import HopeSettings, load_hope_settings
from .pg import PgDatabase

RECENT_BILL_DAYS = 3
RUN_FROM_BJ_HOUR = 10


@dataclass(frozen=True)
class FixtureTransactionBills:
    """Finite in-memory fixtures, deliberately no transport, SDK, endpoint or production configuration."""

    by_day: Mapping[date, bytes]

    def fetch(self, day: date) -> bytes | None:
        return self.by_day.get(day)


def _claim(conn: Any, scope: tuple[str, str, date, str]) -> bool:
    # The durable claim and all writes share one transaction. On crash, both are rolled back.
    return conn.execute("""
        INSERT INTO hope_daily_finance_runs (mchid,appid,day,job_kind,status)
        VALUES (%s,%s,%s,%s,'RUNNING') ON CONFLICT DO NOTHING RETURNING job_kind
        """, scope).fetchone() is not None


def _finish(conn: Any, scope: tuple[str, str, date, str], status: str, clock: Clock) -> None:
    conn.execute("""
        UPDATE hope_daily_finance_runs SET status=%s,finished_at=%s
        WHERE mchid=%s AND appid=%s AND day=%s AND job_kind=%s
        """, (status, clock.now_utc(), *scope))


def _watch(conn: Any, mchid: str, appid: str, clock: Clock) -> int:
    now = clock.now_utc()
    # These are observations of existing facts, not requests to query or move funds.
    observed = conn.execute("""
        WITH scoped AS (SELECT id,out_trade_no,pay_status,first_confirmed_at FROM orders WHERE payment_mchid=%s AND payment_appid=%s)
        SELECT 'PAYMENT_REVIEW' AS signal, o.out_trade_no AS event_key, o.out_trade_no AS order_ref,
               o.pay_status AS local_state FROM scoped o WHERE o.pay_status='ANOMALY_REVIEW'
        UNION ALL
        SELECT 'PAID_WITHOUT_ENTITLEMENT',o.out_trade_no,o.out_trade_no,o.pay_status FROM scoped o
        WHERE o.pay_status='PAID' AND o.first_confirmed_at IS NOT NULL AND NOT EXISTS
            (SELECT 1 FROM experiences e WHERE e.order_id=o.id)
        UNION ALL
        SELECT 'SPLIT_STALE',s.out_order_no,o.out_trade_no,s.status
        FROM scoped o JOIN profit_sharing_intents s ON s.order_id=o.id
        WHERE s.status IN ('FAILED','MANUAL_REVIEW','UNFROZEN')
           OR (s.status IN ('PENDING','PROCESSING','PAUSED','UNFREEZING') AND s.eligible_at <= %s)
        UNION ALL
        SELECT 'REFUND_REVIEW',r.out_refund_no,o.out_trade_no,r.status
        FROM scoped o JOIN refunds r ON r.order_id=o.id
        WHERE r.status IN ('ABNORMAL','SHORT_REFUND_REVIEW','UNKNOWN_PENDING_QUERY')
           OR (r.status IN ('PENDING','PROCESSING') AND r.requested_at <= %s)
        """, (mchid, appid, now - timedelta(minutes=3), now - timedelta(days=1))).fetchall()
    # Use the day's checked rows to clear only this source's disappearing observations.
    with conn.cursor() as cur:
        if observed:
            cur.executemany("""
                INSERT INTO hope_financial_watch
                    (mchid,appid,signal,event_key,order_ref,local_state,first_seen_at,last_seen_at,updated_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (mchid,appid,signal,event_key) DO UPDATE
                    SET local_state=EXCLUDED.local_state,present=TRUE,last_seen_at=EXCLUDED.last_seen_at,
                        updated_at=EXCLUDED.updated_at,occurrences=hope_financial_watch.occurrences+1
                """, [(mchid, appid, r["signal"], r["event_key"], r["order_ref"], r["local_state"],
                       now, now, now) for r in observed])
    conn.execute("""
        UPDATE hope_financial_watch SET present=FALSE,updated_at=%s
        WHERE mchid=%s AND appid=%s AND present AND last_seen_at<%s
        """, (now, mchid, appid, now))
    return len(observed)


def run_local_daily_check(pg: PgDatabase, cfg: HopeSettings, clock: Clock) -> dict[str, Any]:
    now_bj = clock.now_bj()
    if now_bj.hour < RUN_FROM_BJ_HOUR:
        return {"status": "NOT_DUE"}
    today = now_bj.date()
    midnight = now_bj.replace(hour=0, minute=0, second=0, microsecond=0)
    scope = (cfg.wxpay_mchid, cfg.wx_appid, today, "LOCAL_SCAN")
    with pg.transaction("worker") as conn:
        if not _claim(conn, scope):
            return {"status": "ALREADY_CHECKED"}
        bills = conn.execute("""
            SELECT * FROM hope_bill_imports
            WHERE mchid=%s AND bill_day >= %s AND bill_day < %s AND checked_at < %s
            ORDER BY bill_day,bill_kind FOR UPDATE
            """, (cfg.wxpay_mchid, today - timedelta(days=RECENT_BILL_DAYS), today, midnight)).fetchall()
        for bill in bills:
            _checked(conn, bill, cfg.wx_appid, clock.now_utc())
            _audit(conn, clock.now_utc(), "daily-local", "BILL_RECHECKED", "BILL", bill["id"], {},
                   actor_type="WORKER")
        observed = _watch(conn, cfg.wxpay_mchid, cfg.wx_appid, clock)
        _finish(conn, scope, "CHECKED", clock)
    return {"status": "CHECKED", "reviewed_bills": len(bills), "local_alerts": observed}


def run_mock_transaction_pull(pg: PgDatabase, cfg: HopeSettings, clock: Clock,
                              fixture: FixtureTransactionBills | None = None) -> dict[str, str]:
    # No configuration or CLI can enable this path against a production or staging realm.
    if fixture is None:
        return {"status": "DISABLED"}
    if (type(fixture) is not FixtureTransactionBills or cfg is not pg.settings or not pg.settings.mock_mode
            or pg.settings.app_env not in {"test", "development"}):
        raise ValueError("模拟取账仅允许使用测试或开发数据库内的内存样本")
    now_bj = clock.now_bj()
    if now_bj.hour < RUN_FROM_BJ_HOUR:
        return {"status": "NOT_DUE"}
    day = now_bj.date() - timedelta(days=1)
    scope = (cfg.wxpay_mchid, cfg.wx_appid, now_bj.date(), "MOCK_TX_BILL")
    with pg.transaction("worker") as conn:
        if not _claim(conn, scope):
            return {"status": "ALREADY_CHECKED"}
        existing = conn.execute("""
            SELECT id,import_source FROM hope_bill_imports WHERE mchid=%s AND bill_day=%s AND bill_kind='TRANSACTION'
            """, (cfg.wxpay_mchid, day)).fetchone()
        raw = fixture.fetch(day)
        status = "WAITING_BILL"
        if existing:
            status = "EXISTING_REVIEWED" if existing["import_source"] == "OPERATOR_REVIEW" else "ALREADY_IMPORTED"
        elif raw is not None:
            try:
                parsed = parse_bill(raw, "TRANSACTION", day, cfg.wxpay_mchid, cfg.wx_appid)
            except BillError:
                status = "INVALID_FIXTURE"
            else:
                bill, created = _persist_parsed_bill(
                    conn, "TRANSACTION", day, cfg.wxpay_mchid, cfg.wx_appid, parsed, clock.now_utc(),
                    "fixture-only", import_source="MOCK_FIXTURE",
                )
                # A concurrent operator import wins. The fixture never replaces any existing source.
                status = ("IMPORTED" if created else "EXISTING_REVIEWED"
                          if bill["import_source"] == "OPERATOR_REVIEW" else "ALREADY_IMPORTED")
        _finish(conn, scope, status, clock)
        return {"status": status}


def list_local_alerts(pg: PgDatabase, cfg: HopeSettings, *, after: int = 0) -> dict[str, Any]:
    with pg.transaction("api") as conn:
        last = conn.execute("""
            SELECT finished_at FROM hope_daily_finance_runs WHERE mchid=%s AND appid=%s AND job_kind='LOCAL_SCAN'
            AND status='CHECKED' ORDER BY day DESC LIMIT 1
            """, (cfg.wxpay_mchid, cfg.wx_appid)).fetchone()
        rows = conn.execute("""
            SELECT id,signal,order_ref,local_state,first_seen_at,last_seen_at,occurrences
            FROM hope_financial_watch WHERE mchid=%s AND appid=%s AND present AND id>%s
            ORDER BY id LIMIT 51
            """, (cfg.wxpay_mchid, cfg.wx_appid, after)).fetchall()
    return {"alerts": rows[:50], "next_after": rows[49]["id"] if len(rows) > 50 else None,
            "last_scan_at": last["finished_at"] if last else None}


def main() -> None:
    cfg = load_hope_settings()
    clock = Clock()
    pg = PgDatabase(cfg, clock=clock, run_migrations=False)
    try:
        print(run_local_daily_check(pg, cfg, clock))
    finally:
        pg.close()


if __name__ == "__main__":
    main()
