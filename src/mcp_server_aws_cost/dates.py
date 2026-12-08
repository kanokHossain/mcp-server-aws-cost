"""Date parsing, defaults and validation.

All dates in tool inputs and outputs are inclusive calendar dates in UTC
(``YYYY-MM-DD``). Cost Explorer uses an exclusive end date, so the conversion
happens in one place: :meth:`DateRange.to_ce`.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

MAX_DAILY_DAYS = 93


class InputError(ValueError):
    """Raised when a tool argument is malformed or out of range."""


@dataclass(frozen=True)
class DateRange:
    start: date
    end: date  # inclusive

    @property
    def end_exclusive(self) -> date:
        return self.end + timedelta(days=1)

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def to_ce(self) -> dict[str, str]:
        """Return a Cost Explorer ``TimePeriod`` (end exclusive)."""
        return {"Start": self.start.isoformat(), "End": self.end_exclusive.isoformat()}

    def as_dict(self) -> dict[str, str]:
        return {"start": self.start.isoformat(), "end": self.end.isoformat()}


def utc_today() -> date:
    return datetime.now(timezone.utc).date()


def parse_date(value: str, field: str) -> date:
    try:
        return date.fromisoformat(value.strip())
    except (ValueError, AttributeError) as exc:
        raise InputError(f"{field} must be a date in YYYY-MM-DD format, got {value!r}") from exc


def first_of_month(day: date) -> date:
    return day.replace(day=1)


def last_of_month(day: date) -> date:
    return day.replace(day=calendar.monthrange(day.year, day.month)[1])


def add_months(day: date, months: int) -> date:
    """Shift a date by whole months, clamping the day to the target month's length."""
    month_index = day.month - 1 + months
    year = day.year + month_index // 12
    month = month_index % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def month_to_date(today: date) -> DateRange:
    return DateRange(first_of_month(today), today)


def previous_full_month(today: date) -> DateRange:
    start = add_months(first_of_month(today), -1)
    return DateRange(start, last_of_month(start))


def resolve_range(
    start_date: str | None,
    end_date: str | None,
    today: date,
    default: DateRange | None = None,
) -> DateRange:
    """Resolve optional inclusive start/end strings into a validated range.

    - Both omitted: ``default`` (month to date if not given).
    - Only start: start through today.
    - Only end: the first day of the end date's month through end.
    - End dates in the future are clamped to today.
    """
    start_date = (start_date or "").strip() or None
    end_date = (end_date or "").strip() or None
    if start_date is None and end_date is None:
        return default or month_to_date(today)

    end = parse_date(end_date, "end_date") if end_date else today
    start = parse_date(start_date, "start_date") if start_date else first_of_month(end)

    if start > today:
        raise InputError(
            f"start_date {start.isoformat()} is in the future; costs are only available up to today"
        )
    end = min(end, today)
    if start > end:
        raise InputError(f"start_date {start.isoformat()} is after end_date {end.isoformat()}")
    return DateRange(start, end)


def check_granularity(granularity: str, period: DateRange) -> str:
    value = granularity.strip().upper()
    if value not in ("DAILY", "MONTHLY"):
        raise InputError("granularity must be DAILY or MONTHLY")
    if value == "DAILY" and period.days > MAX_DAILY_DAYS:
        raise InputError(
            f"DAILY granularity is limited to {MAX_DAILY_DAYS} days per query "
            f"(requested {period.days}); use MONTHLY or a shorter range"
        )
    return value
