from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

BJ_TZ = ZoneInfo("Asia/Shanghai")
UTC = timezone.utc


class Clock:
    """Trusted controllable clock for HOPE V1. Always timezone-aware UTC."""

    def __init__(self, fixed_utc: datetime | None = None) -> None:
        self._fixed_utc: datetime | None = None
        if fixed_utc is not None:
            self.set(fixed_utc)

    def set(self, dt: datetime) -> None:
        if dt.tzinfo is None:
            raise ValueError("Clock timestamp must be timezone-aware")
        self._fixed_utc = dt.astimezone(UTC)

    def advance(self, **kwargs: float) -> datetime:
        base = self.now_utc()
        nxt = base + timedelta(**kwargs)
        self._fixed_utc = nxt
        return nxt

    def reset_system(self) -> None:
        self._fixed_utc = None

    def now_utc(self) -> datetime:
        if self._fixed_utc is not None:
            return self._fixed_utc
        return datetime.now(UTC)

    def now_bj(self) -> datetime:
        return self.now_utc().astimezone(BJ_TZ)

    def today_bj(self) -> date:
        return self.now_bj().date()


def add_calendar_months(base: date, months: int) -> date:
    """Add natural calendar months; clamp to target month end if day doesn't exist."""
    zero_based = (base.month - 1) + months
    year = base.year + zero_based // 12
    month = (zero_based % 12) + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(base.day, last_day))


def add_calendar_years(base: date, years: int) -> date:
    return add_calendar_months(base, years * 12)


def unlock_date_bounds_for_bj_day(pay_day: date) -> tuple[date, date, date]:
    """Return (min_date, max_date, default_date) for a given Beijing payment date."""
    min_d = add_calendar_months(pay_day, 6)
    max_d = add_calendar_years(pay_day, 3)
    default_d = add_calendar_years(pay_day, 1)
    return min_d, max_d, default_d


def end_of_bj_day_utc(day: date) -> datetime:
    """Return 23:59:59.999999 Asia/Shanghai converted to UTC (quote validity cutoff)."""
    next_day_midnight = datetime(day.year, day.month, day.day, 0, 0, 0, tzinfo=BJ_TZ) + timedelta(days=1)
    return next_day_midnight.astimezone(UTC)


def bj_midnight_utc(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 0, 0, 0, tzinfo=BJ_TZ).astimezone(UTC)


def checkout_unlock_date_window(
    now_utc: datetime,
    pay_window_minutes: int = 15,
) -> tuple[date, date, date, bool]:
    """
    Compute valid unlock date range [min_d, max_d] and default_d for checkout.
    If the payment window [now, now + pay_window_minutes] can cross Beijing midnight,
    take the intersection of valid ranges across all possible Beijing payment dates.
    Returns (min_d, max_d, default_d, spans_midnight).
    """
    start_bj = now_utc.astimezone(BJ_TZ)
    # WeChat JSAPI extends <1min time_expire to at least 1 minute
    effective_minutes = max(1, pay_window_minutes)
    end_bj = (now_utc + timedelta(minutes=effective_minutes)).astimezone(BJ_TZ)

    d_start = start_bj.date()
    d_end = end_bj.date()
    if d_start == d_end:
        min_d, max_d, default_d = unlock_date_bounds_for_bj_day(d_start)
        return min_d, max_d, default_d, False

    min_1, max_1, default_1 = unlock_date_bounds_for_bj_day(d_start)
    min_2, max_2, _ = unlock_date_bounds_for_bj_day(d_end)
    inter_min = max(min_1, min_2)
    inter_max = min(max_1, max_2)
    # Default stays next year same day from start day if inside intersection, else clamp
    default_d = min(max(default_1, inter_min), inter_max)
    return inter_min, inter_max, default_d, True


def is_unlock_date_valid_for_paid_at(unlock_date: date, paid_at_utc: datetime) -> bool:
    pay_day = paid_at_utc.astimezone(BJ_TZ).date()
    min_d, max_d, _ = unlock_date_bounds_for_bj_day(pay_day)
    return min_d <= unlock_date <= max_d


def is_unlocked(unlock_date: date, now_utc: datetime) -> bool:
    """Unlock strictly at 00:00 Asia/Shanghai on unlock_date."""
    return now_utc.astimezone(BJ_TZ).date() >= unlock_date


def is_within_write_window(paid_at_utc: datetime, now_utc: datetime) -> bool:
    """Allowed write interval: paid_at <= now < paid_at + 24h."""
    deadline = paid_at_utc + timedelta(hours=24)
    return paid_at_utc <= now_utc < deadline


def remaining_days_to_unlock(unlock_date: date, now_utc: datetime) -> int:
    today = now_utc.astimezone(BJ_TZ).date()
    return max(0, (unlock_date - today).days)
