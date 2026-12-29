"""Once-daily financial checks; call as a separate read/metadata-only job, not a payment task."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Mapping

from fastapi import HTTPException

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


def _watch(conn: Any, mchid: str, appid: str, clock: Clock, wx_profile=None) -> int:
    now = clock.now_utc()
    # These are observations of existing facts, not requests to query or move funds.
    observed = conn.execute("""
        WITH scoped AS (SELECT id,out_trade_no,pay_status,first_confirmed_at,amount_fen FROM orders
                        WHERE payment_mchid=%s AND payment_appid=%s),
        observations AS (
          SELECT 'PAYMENT_REVIEW' AS signal, o.out_trade_no AS order_ref, o.pay_status AS local_state
          FROM scoped o WHERE o.pay_status='ANOMALY_REVIEW'
          UNION ALL
          SELECT 'PAID_WITHOUT_ENTITLEMENT',o.out_trade_no,o.pay_status FROM scoped o
          WHERE o.pay_status='PAID' AND o.first_confirmed_at IS NOT NULL AND NOT EXISTS
              (SELECT 1 FROM experiences e WHERE e.order_id=o.id)
          UNION ALL
          SELECT 'DUPLICATE_PAYMENT_REVIEW',o.out_trade_no,'OPEN_COMPLAINT'
          FROM scoped o JOIN after_sales_appeals a ON a.order_id=o.id
          WHERE a.reason_code IN ('DUPLICATE','DUPLICATE_CHARGE') AND a.status IN ('SUBMITTED','UNDER_REVIEW')
          UNION ALL
          SELECT CASE WHEN s.unfreeze_channel_closed_at IS NOT NULL OR s.status IN ('FAILED','MANUAL_REVIEW','UNFROZEN') THEN 'SPLIT_REVIEW' ELSE 'SPLIT_STALE' END,
                 o.out_trade_no,s.status
          FROM scoped o JOIN profit_sharing_intents s ON s.order_id=o.id
          WHERE s.unfreeze_channel_closed_at IS NOT NULL OR s.status IN ('FAILED','MANUAL_REVIEW')
             OR (s.status='UNFROZEN' AND NOT (o.pay_status='REFUNDED' AND s.unfreeze_executed
                  AND s.receiver_success_at IS NULL AND o.amount_fen <= COALESCE((
                    SELECT sum(r.actual_refund_fen) FROM refunds r WHERE r.order_id=o.id AND (
                      (r.status='SUCCESS' AND r.attribution_verified_at<=%s)
                      OR (r.status='MANUAL_COMPLETED' AND r.succeeded_at<=%s))),0)))
             OR (s.status IN ('PENDING','PROCESSING','PAUSED','UNFREEZING') AND s.eligible_at <= %s)
          UNION ALL
          SELECT 'REFUND_REVIEW',o.out_trade_no,r.status FROM scoped o JOIN refunds r ON r.order_id=o.id
          WHERE r.status IN ('ABNORMAL','SHORT_REFUND_REVIEW','UNKNOWN_PENDING_QUERY')
             OR (r.status IN ('PENDING','PROCESSING') AND r.requested_at <= %s)
          UNION ALL
          SELECT 'EXPIRY_CLEANUP',o.out_trade_no,'FAILED' FROM scoped o JOIN experiences e ON e.order_id=o.id JOIN background_jobs j ON j.dedupe_key ~ ('^deadline_cleanup:'||e.id||'(:seat:[0-9]+)?$')
          WHERE j.job_type='EXPERIENCE_DEADLINE_CLEANUP' AND j.status='FAILED'
          UNION ALL
          SELECT 'REMINDER_REVIEW',o.out_trade_no,s.status FROM scoped o JOIN experiences e ON e.order_id=o.id
          JOIN sms_subscriptions s ON s.experience_id=e.id WHERE s.status IN ('UNKNOWN_PENDING_QUERY','FAILED_FINAL')
        )
        SELECT signal,order_ref AS event_key,order_ref,string_agg(DISTINCT local_state,',' ORDER BY local_state) AS local_state
        FROM observations GROUP BY signal,order_ref
        """, (mchid, appid, now, now, now - timedelta(minutes=3), now - timedelta(days=1))).fetchall()
    if wx_profile:
        # Profile is derived from currently enabled, verified configuration only.
        observed+=conn.execute("""SELECT 'WX_REMINDER' AS signal,o.out_trade_no AS event_key,o.out_trade_no AS order_ref,
              string_agg(DISTINCT w.status,',' ORDER BY w.status) AS local_state
            FROM wechat_unlock_reminders w JOIN experiences e ON e.id=w.experience_id JOIN orders o ON o.id=e.order_id
            WHERE o.payment_mchid=%s AND o.payment_appid=%s AND w.profile=%s AND
               (w.status IN ('FAILED','UNKNOWN') OR (w.status='ACTIVE' AND
                (w.unlock_date<%s OR (w.unlock_date=%s AND %s)))) GROUP BY o.out_trade_no""",
            (mchid,appid,wx_profile,clock.today_bj(),clock.today_bj(),clock.now_bj().hour>=22)).fetchall()
        if not conn.execute("""SELECT 1 FROM wechat_reminder_workers WHERE profile=%s
               AND verified_at BETWEEN %s AND %s""",(wx_profile,now-timedelta(minutes=3),now+timedelta(seconds=5))).fetchone():
            observed.append(dict(signal="WX_WORKER",event_key="wx_worker",order_ref="",local_state="NO_FRESH_HEARTBEAT"))
    # Use the day's checked rows to clear only this source's disappearing observations.
    with conn.cursor() as cur:
        if observed:
            cur.executemany("""
                INSERT INTO hope_financial_watch
                    (mchid,appid,signal,event_key,order_ref,local_state,first_seen_at,last_seen_at,updated_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (mchid,appid,signal,event_key) DO UPDATE
                    SET local_state=EXCLUDED.local_state,present=TRUE,last_seen_at=EXCLUDED.last_seen_at,
                        updated_at=EXCLUDED.updated_at,resolved_at=NULL,
                        reviewed_at=CASE WHEN hope_financial_watch.present THEN hope_financial_watch.reviewed_at ELSE NULL END,
                        occurrences=hope_financial_watch.occurrences+1
                """, [(mchid, appid, r["signal"], r["event_key"], r["order_ref"], r["local_state"],
                       now, now, now) for r in observed])
    conn.execute("""
        UPDATE hope_financial_watch SET present=FALSE,resolved_at=%s,updated_at=%s
        WHERE mchid=%s AND appid=%s AND present AND last_seen_at<%s
        """, (now, now, mchid, appid, now))
    return len(observed)


def _scheduled_watch(conn, mchid, appid, clock, *, minimum_interval: int, wx_profile=None) -> int | None:
    """One read-only-to-finance scan per scope even with more than one scanner."""
    now=clock.now_utc()
    conn.execute("INSERT INTO hope_watch_scans(mchid,appid) VALUES (%s,%s) ON CONFLICT DO NOTHING",(mchid,appid))
    row=conn.execute("SELECT last_scan_at FROM hope_watch_scans WHERE mchid=%s AND appid=%s FOR UPDATE",
                     (mchid,appid)).fetchone()
    if row["last_scan_at"] and (now <= row["last_scan_at"] or now < row["last_scan_at"] + timedelta(seconds=minimum_interval)):
        return None
    count=_watch(conn,mchid,appid,clock,wx_profile)
    conn.execute("UPDATE hope_watch_scans SET last_scan_at=%s WHERE mchid=%s AND appid=%s",(now,mchid,appid))
    return count


def _configured_wx_key(cfg):
    from .wechat_reminder import approved_profile,profile_fingerprint
    profile=approved_profile(cfg)
    return profile_fingerprint(cfg,profile) if profile else None


def run_operational_alert_scan(pg: PgDatabase, cfg: HopeSettings, clock: Clock) -> dict[str, Any]:
    with pg.transaction("worker") as conn:
        conn.execute("SET LOCAL statement_timeout = '8s'")
        count=_scheduled_watch(conn,cfg.wxpay_mchid,cfg.wx_appid,clock,minimum_interval=10,wx_profile=_configured_wx_key(cfg))
    return {"status":"CHECKED" if count is not None else "NOT_DUE","observed":count}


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
        observed = _scheduled_watch(conn, cfg.wxpay_mchid, cfg.wx_appid, clock, minimum_interval=0,wx_profile=_configured_wx_key(cfg))
        if observed is None:
            observed = conn.execute("""SELECT count(*) AS n FROM hope_financial_watch
                WHERE mchid=%s AND appid=%s AND present""", (cfg.wxpay_mchid,cfg.wx_appid)).fetchone()["n"]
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


def list_local_alerts(pg: PgDatabase, cfg: HopeSettings, *, after: int = 0, include_cleared: bool = False) -> dict[str, Any]:
    with pg.transaction("api") as conn:
        last = conn.execute("SELECT last_scan_at FROM hope_watch_scans WHERE mchid=%s AND appid=%s",
                            (cfg.wxpay_mchid,cfg.wx_appid)).fetchone()
        rows = conn.execute("""
            SELECT id,signal,order_ref,local_state,first_seen_at,last_seen_at,occurrences,
                   present,resolved_at,assigned_to,reviewer,reviewed_at,next_step
            FROM hope_financial_watch WHERE mchid=%s AND appid=%s AND (present OR %s) AND id>%s
            ORDER BY id LIMIT 51
            """, (cfg.wxpay_mchid, cfg.wx_appid, include_cleared, after)).fetchall()
    return {"alerts": rows[:50], "next_after": rows[49]["id"] if len(rows) > 50 else None,
            "last_scan_at": last["last_scan_at"] if last else None}


def save_alert_review(pg: PgDatabase, cfg: HopeSettings, clock: Clock, alert_id: int,
                      *, operator: str, assigned_to: str, next_step: str) -> dict[str, Any]:
    with pg.transaction("api") as conn:
        row = conn.execute("""UPDATE hope_financial_watch SET assigned_to=%s,reviewer=%s,
                reviewed_at=%s,next_step=%s
            WHERE id=%s AND mchid=%s AND appid=%s AND present RETURNING id""",
            (assigned_to,operator,clock.now_utc(),next_step,alert_id,cfg.wxpay_mchid,cfg.wx_appid)).fetchone()
        if not row:
            raise HTTPException(404,"未结预警不存在")
        _audit(conn,clock.now_utc(),operator,"OPERATIONAL_ALERT_REVIEWED","ALERT",alert_id,
               {"assigned_to":assigned_to,"next_step":next_step})
    return {"id":alert_id,"reviewed":True}


def main() -> None:
    cli = argparse.ArgumentParser(description="HOPE 独立的本地复核和只读微信取账任务")
    cli.add_argument("--fetch-wechat", action="store_true", help="显式开启真实取账；默认仅本地复核")
    cli.add_argument("--bill-day", type=date.fromisoformat, help="只读回补指定账日，默认昨天并重试近期待取账")
    cli.add_argument("--retry-failed", action="store_true", help="修正终止错误后，重试明确日期的账单")
    args = cli.parse_args()
    if args.retry_failed and not (args.fetch_wechat and args.bill_day):
        cli.error("--retry-failed 须与 --fetch-wechat 和 --bill-day 一起使用")
    if args.bill_day and not args.fetch_wechat:
        cli.error("--bill-day 须与 --fetch-wechat 一起使用")
    cfg = load_hope_settings()
    if args.fetch_wechat and (cfg.mock_mode or not cfg.base.wxpay_public_key_id):
        cli.error("只能在实际商户模式并配有微信支付固定公钥时启用官方取账")
    clock = Clock()
    if args.bill_day and not 1 <= (clock.today_bj() - args.bill_day).days <= 89:
        cli.error("选择已结束且在 89 天内的北京时间账日")
    pg = PgDatabase(cfg,clock=clock,run_migrations=False,role="worker")
    try:
        print(run_local_daily_check(pg, cfg, clock))
        if args.fetch_wechat:
            from ..wechat_bill_download import OfficialBillError
            from ..wechat_pay import WeChatPayError, WeChatPayGateway
            from .bill_live_jobs import fetch_official_statement, recent_unavailable_days

            try:
                provider = WeChatPayGateway(cfg.base).official_bill_reader()
            except (OfficialBillError, WeChatPayError):
                cli.exit(status=1, message="官方取账客户端配置无效；保留待取账，请核对公钥和商户配置。\n")
            day = args.bill_day or clock.today_bj() - timedelta(days=1)
            targets = [(day, "TRANSACTION"), (day, "SPLIT")]
            if not args.bill_day:
                targets.extend(recent_unavailable_days(pg, cfg, clock))
            for bill_day, kind in targets:
                print({"bill_day": bill_day.isoformat(),
                       **fetch_official_statement(pg, cfg, clock, provider, bill_day, kind,
                                                  retry_failed=args.retry_failed)})
    finally:
        pg.close()


if __name__ == "__main__":
    main()
