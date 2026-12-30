"""Daily DeepSeek reservations shared by all API replicas on one database."""
from datetime import date

from fastapi import HTTPException
from pydantic import BaseModel, Field

from .clock import BJ_TZ
from .config import ATTEMPTS_PER_PERSON, MAX_AI_DAY_BUDGET, MAX_GUIDE_ATTEMPTS, MAX_TONE_ATTEMPTS
from .pair_state import UNAVAILABLE_PAIRS_SQL
from .refund_entitlements import BUYER_ENDED


class CapacityChange(BaseModel, extra="forbid"):
    people: int = Field(strict=True, ge=0, le=MAX_AI_DAY_BUDGET // ATTEMPTS_PER_PERSON)
    revision: int = Field(strict=True, ge=0)
    day: date


def lock_capacity(conn):
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('hope:checkout:ai', 0))")


def current_setting(conn, fallback):
    return conn.execute(
        "SELECT day_limit, revision FROM ai_capacity_changes ORDER BY revision DESC LIMIT 1"
    ).fetchone() or {"day_limit": fallback, "revision": 0}


def commitments(conn, now):
    return conn.execute(
        f"""
        SELECT COALESCE((SELECT attempts FROM ai_daily_budgets WHERE budget_date=%(day)s), 0) AS used,
               COALESCE((SELECT SUM(seat_count) FROM orders
                  WHERE pay_status='UNPAID'
                    -- Cashier parameters are persisted before delivery. A payment
                    -- may have succeeded before expiry with notification still pending.
                    AND (order_expires_at>%(now)s OR pay_params_json IS NOT NULL)), 0) * %(per_seat)s
             + COALESCE((SELECT SUM(
                    GREATEST(0, %(guide)s - COALESCE(b.guide_attempts, 0))
                  + GREATEST(0, %(tone)s - COALESCE(b.tone_attempts, 0)))
                FROM experiences e JOIN seats s ON s.experience_id=e.id
                LEFT JOIN ai_seat_budgets b ON b.seat_id=s.id
                WHERE COALESCE(s.write_deadline_at,e.write_deadline_at)>%(now)s AND s.status IN ('AVAILABLE','INVITED','CLAIMED')
                  AND NOT EXISTS (SELECT 1 FROM sealed_wishes w WHERE w.seat_id=s.id)
                  AND NOT (s.role='BUYER' AND {BUYER_ENDED})
                  AND NOT EXISTS (SELECT 1 FROM ({UNAVAILABLE_PAIRS_SQL}) p
                                  WHERE p.seat_id=s.id AND p.claimed_by_user_id=s.holder_user_id)), 0)
             AS protected
        """,
        {"day": now.astimezone(BJ_TZ).date(), "now": now,
         "per_seat": ATTEMPTS_PER_PERSON, "guide": MAX_GUIDE_ATTEMPTS, "tone": MAX_TONE_ATTEMPTS},
    ).fetchone()


def capacity_report(pg, cfg, clock, change=None, operator=None):
    with pg.transaction("api") as conn:
        lock_capacity(conn)
        now = clock.now_utc()
        day = now.astimezone(BJ_TZ).date()
        setting = current_setting(conn, cfg.ai_day_attempt_budget)
        totals = commitments(conn, now)
        used, protected = int(totals["used"]), int(totals["protected"])
        if change is not None:
            if change.revision != setting["revision"] or day != change.day:
                raise HTTPException(409, "设置或日期已变化，请刷新后重新核对")
            limit = change.people * ATTEMPTS_PER_PERSON
            if limit < used + protected and not (limit == 0 and protected == 0):
                minimum = (used + protected + ATTEMPTS_PER_PERSON - 1) // ATTEMPTS_PER_PERSON
                raise HTTPException(409, f"今日已用 {used} 次，还需保障 {protected} 次，请至少填写 {minimum} 人")
            setting = conn.execute(
                """INSERT INTO ai_capacity_changes(changed_at, operator_id, previous_limit, day_limit, used, protected)
                   VALUES (%s,%s,%s,%s,%s,%s) RETURNING day_limit, revision""",
                (now, operator, setting["day_limit"], limit, used, protected),
            ).fetchone()
        available = max(0, setting["day_limit"] - used - protected)
        return {**setting, "day": day.isoformat(), "used": used, "protected": protected,
                "available": available, "available_seats": available // ATTEMPTS_PER_PERSON,
                "attempts_per_person": ATTEMPTS_PER_PERSON,
                "max_people": MAX_AI_DAY_BUDGET // ATTEMPTS_PER_PERSON}
