"""Official daily statement retrieval with durable metadata-only leases."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Protocol

from ..wechat_bill_download import OfficialBillError
from .bill_reconcile import BillError, _persist_parsed_bill, parse_bill
from .clock import Clock
from .config import HopeSettings
from .pg import PgDatabase

RETRY_AFTER = timedelta(minutes=30)
LEASE_FOR = timedelta(minutes=3)
ATTEMPTS_PER_DAY = 3
MAX_BACKFILL_DAYS = 89


class OfficialStatementProvider(Protocol):
    def fetch(self, bill_kind: str, day: date) -> bytes: ...


def fetch_official_statement(pg: PgDatabase, cfg: HopeSettings, clock: Clock,
                             provider: OfficialStatementProvider, day: date, kind: str, *,
                             retry_failed: bool = False) -> dict[str, Any]:
    now = clock.now_utc()
    today = clock.today_bj()
    if not 1 <= (today-day).days <= MAX_BACKFILL_DAYS or kind not in {"TRANSACTION", "SPLIT"}:
        raise ValueError("请选择支持的账单类型和北京时间已结束、89 天内的账日")
    if day == today - timedelta(days=1) and clock.now_bj().hour < 10:
        return {"kind": kind, "status": "NOT_DUE"}
    scope = (cfg.wxpay_mchid, cfg.wx_appid, day, kind)
    with pg.transaction("worker") as conn:
        old = conn.execute("""
            SELECT id FROM hope_bill_imports WHERE mchid=%s AND bill_day=%s AND bill_kind=%s
            """, (cfg.wxpay_mchid, day, kind)).fetchone()
        if old:
            return {"kind": kind, "status": "ALREADY_IMPORTED"}
        lease = conn.execute("""
            INSERT INTO hope_wechat_bill_fetch (mchid,appid,bill_day,bill_kind,status,attempts,attempt_day,
                                               next_attempt_at,last_attempt_at)
            VALUES (%s,%s,%s,%s,'RUNNING',1,%s,%s,%s)
            ON CONFLICT (mchid,appid,bill_day,bill_kind) DO UPDATE SET
                status='RUNNING',last_attempt_at=EXCLUDED.last_attempt_at,next_attempt_at=EXCLUDED.next_attempt_at,
                completed_at=NULL,lease_version=hope_wechat_bill_fetch.lease_version+1,
                attempts=CASE WHEN hope_wechat_bill_fetch.attempt_day=EXCLUDED.attempt_day
                              THEN hope_wechat_bill_fetch.attempts+1 ELSE 1 END,
                attempt_day=EXCLUDED.attempt_day
            WHERE (hope_wechat_bill_fetch.status IN ('RUNNING','WAITING_BILL','TEMP_UNAVAILABLE')
                 OR (%s AND hope_wechat_bill_fetch.status IN ('FETCH_ERROR','INTEGRITY_FAILED','FORMAT_REVIEW')))
                AND hope_wechat_bill_fetch.next_attempt_at <= EXCLUDED.last_attempt_at
                AND (hope_wechat_bill_fetch.attempt_day<>EXCLUDED.attempt_day OR hope_wechat_bill_fetch.attempts < %s)
            RETURNING lease_version
            """, (*scope, today, now + LEASE_FOR, now, retry_failed, ATTEMPTS_PER_DAY)).fetchone()
        if not lease:
            prior = conn.execute("""
                SELECT status FROM hope_wechat_bill_fetch WHERE mchid=%s AND appid=%s AND bill_day=%s AND bill_kind=%s
                """, scope).fetchone()
            return {"kind": kind, "status": prior["status"], "skipped": True}

    parsed = None
    result = "FETCH_ERROR"
    try:
        raw = provider.fetch(kind, day)
        if kind == "SPLIT":
            from .bill_official_split import parse_official_split
            parsed = parse_official_split(raw, day, cfg.wxpay_mchid, cfg.wx_appid)
        else:
            parsed = parse_bill(raw, "TRANSACTION", day, cfg.wxpay_mchid, cfg.wx_appid)
    except BillError:
        result = "FORMAT_REVIEW"
    except OfficialBillError as exc:
        result = {
            "WAITING_BILL": "WAITING_BILL", "TEMP_UNAVAILABLE": "TEMP_UNAVAILABLE",
            "INTEGRITY_FAILED": "INTEGRITY_FAILED", "BAD_METADATA_SIGNATURE": "INTEGRITY_FAILED",
            "FILE_LIMIT": "FORMAT_REVIEW", "FORMAT_REVIEW": "FORMAT_REVIEW",
        }.get(exc.state, "FETCH_ERROR")

    end = clock.now_utc()
    with pg.transaction("worker") as conn:
        current = conn.execute("""
            SELECT status,lease_version FROM hope_wechat_bill_fetch
            WHERE mchid=%s AND appid=%s AND bill_day=%s AND bill_kind=%s FOR UPDATE
            """, scope).fetchone()
        if not current or current["status"] != "RUNNING" or current["lease_version"] != lease["lease_version"]:
            return {"kind": kind, "status": "LEASE_REPLACED"}
        if parsed is not None:
            bill, created = _persist_parsed_bill(conn, kind, day, cfg.wxpay_mchid, cfg.wx_appid, parsed, end,
                                                 "wechat-bill", import_source="WECHAT_OFFICIAL")
            result = ("IMPORTED" if created else "ALREADY_IMPORTED"
                      if bill["content_digest"] == parsed.content_digest else "SOURCE_CONFLICT")
        conn.execute("""
            UPDATE hope_wechat_bill_fetch SET status=%s,completed_at=%s,next_attempt_at=%s
            WHERE mchid=%s AND appid=%s AND bill_day=%s AND bill_kind=%s
            """, (result, end, end + RETRY_AFTER, *scope))
    return {"kind": kind, "status": result}


def recent_unavailable_days(pg: PgDatabase, cfg: HopeSettings, clock: Clock) -> list[tuple[date, str]]:
    """Recover bounded earlier transient failures without downloading unrequested older history."""
    yesterday = clock.today_bj() - timedelta(days=1)
    with pg.transaction("worker") as conn:
        rows = conn.execute("""
            SELECT bill_day,bill_kind FROM hope_wechat_bill_fetch WHERE mchid=%s AND appid=%s
               AND bill_day >= %s AND bill_day < %s AND status IN ('RUNNING','WAITING_BILL','TEMP_UNAVAILABLE')
            ORDER BY bill_day DESC,bill_kind
            """, (cfg.wxpay_mchid, cfg.wx_appid, yesterday - timedelta(days=2), yesterday)).fetchall()
    return [(row["bill_day"], row["bill_kind"]) for row in rows]
