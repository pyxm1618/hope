from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

BJ_TZ = ZoneInfo("Asia/Shanghai")
UTC = timezone.utc


def require_aware_utc(dt: datetime, *, name: str = "datetime") -> datetime:
    """Reject naive datetimes and normalize to UTC before any arithmetic."""
    if not isinstance(dt, datetime) or dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")
    return dt.astimezone(UTC)


class Clock:
    """Trusted controllable clock for HOPE V1. Always returns timezone-aware UTC."""

    def __init__(self, fixed_utc: datetime | None = None) -> None:
        self._fixed_utc: datetime | None = None
        if fixed_utc is not None:
            self.set(fixed_utc)

    @property
    def is_fixed(self) -> bool:
        return self._fixed_utc is not None

    def set(self, dt: datetime) -> None:
        self._fixed_utc = require_aware_utc(dt, name="fixed_utc")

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
    """Return exclusive quote validity cutoff (next Beijing day 00:00:00 in UTC). Valid iff now < cutoff."""
    next_day_midnight = datetime(day.year, day.month, day.day, 0, 0, 0, tzinfo=BJ_TZ) + timedelta(days=1)
    return next_day_midnight.astimezone(UTC)


def is_quote_valid(quote_valid_until_utc: datetime, now_utc: datetime) -> bool:
    return require_aware_utc(now_utc, name="now_utc") < require_aware_utc(
        quote_valid_until_utc, name="quote_valid_until_utc"
    )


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
    """
    now_norm = require_aware_utc(now_utc, name="now_utc")
    start_bj = now_norm.astimezone(BJ_TZ)
    effective_minutes = max(1, int(pay_window_minutes))
    end_bj = (now_norm + timedelta(minutes=effective_minutes)).astimezone(BJ_TZ)

    d_start = start_bj.date()
    d_end = end_bj.date()
    if d_start == d_end:
        min_d, max_d, default_d = unlock_date_bounds_for_bj_day(d_start)
        return min_d, max_d, default_d, False

    min_1, max_1, default_1 = unlock_date_bounds_for_bj_day(d_start)
    min_2, max_2, _ = unlock_date_bounds_for_bj_day(d_end)
    inter_min = max(min_1, min_2)
    inter_max = min(max_1, max_2)
    default_d = min(max(default_1, inter_min), inter_max)
    return inter_min, inter_max, default_d, True


def is_unlock_date_valid_for_paid_at(unlock_date: date, paid_at_utc: datetime) -> bool:
    pay_day = require_aware_utc(paid_at_utc, name="paid_at_utc").astimezone(BJ_TZ).date()
    min_d, max_d, _ = unlock_date_bounds_for_bj_day(pay_day)
    return min_d <= unlock_date <= max_d


def is_unlocked(unlock_date: date, now_utc: datetime) -> bool:
    """Unlock strictly at 00:00 Asia/Shanghai on unlock_date."""
    return require_aware_utc(now_utc, name="now_utc").astimezone(BJ_TZ).date() >= unlock_date


def order_deadline(order: dict, paid_at: datetime) -> datetime:
    return require_aware_utc(paid_at) + timedelta(hours={1: 24, 2: 72}[order["product_version"]])


def anniversary(paid_at: datetime) -> date:
    return add_calendar_years(require_aware_utc(paid_at).astimezone(BJ_TZ).date(), 1)


def is_within_write_window(paid_at_utc: datetime, now_utc: datetime, deadline_utc: datetime | None = None) -> bool:
    """Use the persisted deadline. Two-argument calls retain the original 24-hour contract."""
    paid_norm = require_aware_utc(paid_at_utc, name="paid_at_utc")
    now_norm = require_aware_utc(now_utc, name="now_utc")
    deadline = require_aware_utc(deadline_utc) if deadline_utc is not None else paid_norm + timedelta(hours=24)
    return paid_norm - timedelta(seconds=60) <= now_norm < deadline


def remaining_days_to_unlock(unlock_date: date, now_utc: datetime) -> int:
    today = require_aware_utc(now_utc, name="now_utc").astimezone(BJ_TZ).date()
    return max(0, (unlock_date - today).days)
