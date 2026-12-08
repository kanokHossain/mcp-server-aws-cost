from datetime import date

import pytest

from mcp_server_aws_cost.dates import (
    DateRange,
    InputError,
    add_months,
    check_granularity,
    month_to_date,
    previous_full_month,
    resolve_range,
)

TODAY = date(2026, 12, 9)


def test_defaults_to_month_to_date():
    assert resolve_range(None, None, TODAY) == DateRange(date(2026, 12, 1), TODAY)


def test_empty_strings_mean_omitted():
    assert resolve_range("", " ", TODAY) == DateRange(date(2026, 12, 1), TODAY)


def test_custom_default_is_used():
    default = DateRange(date(2026, 11, 1), date(2026, 11, 30))
    assert resolve_range(None, None, TODAY, default=default) == default


def test_only_start_runs_to_today():
    assert resolve_range("2026-11-15", None, TODAY) == DateRange(date(2026, 11, 15), TODAY)


def test_only_end_starts_at_first_of_that_month():
    assert resolve_range(None, "2026-10-20", TODAY) == DateRange(
        date(2026, 10, 1), date(2026, 10, 20)
    )


def test_future_end_is_clamped_to_today():
    assert resolve_range("2026-12-01", "2027-03-01", TODAY).end == TODAY


def test_start_after_end_is_rejected():
    with pytest.raises(InputError, match="after end_date"):
        resolve_range("2026-11-20", "2026-11-10", TODAY)


def test_future_start_is_rejected():
    with pytest.raises(InputError, match="future"):
        resolve_range("2027-01-01", None, TODAY)


@pytest.mark.parametrize("bad", ["2026/12/01", "yesterday", "2026-13-01"])
def test_malformed_dates_are_rejected(bad):
    with pytest.raises(InputError, match="YYYY-MM-DD"):
        resolve_range(bad, "2026-12-05", TODAY)


def test_ce_time_period_uses_exclusive_end():
    assert DateRange(date(2026, 11, 1), date(2026, 11, 30)).to_ce() == {
        "Start": "2026-11-01",
        "End": "2026-12-01",
    }


def test_add_months_clamps_day_and_crosses_years():
    assert add_months(date(2026, 3, 31), -1) == date(2026, 2, 28)
    assert add_months(date(2026, 1, 15), -1) == date(2025, 12, 15)
    assert add_months(date(2026, 12, 15), 1) == date(2027, 1, 15)


def test_month_helpers():
    assert month_to_date(TODAY) == DateRange(date(2026, 12, 1), TODAY)
    assert previous_full_month(date(2026, 3, 5)) == DateRange(date(2026, 2, 1), date(2026, 2, 28))
    assert previous_full_month(date(2026, 1, 1)) == DateRange(date(2025, 12, 1), date(2025, 12, 31))


def test_granularity_validation():
    short = DateRange(date(2026, 11, 1), date(2026, 11, 30))
    long = DateRange(date(2026, 1, 1), date(2026, 11, 30))
    assert check_granularity("daily", short) == "DAILY"
    assert check_granularity("MONTHLY", long) == "MONTHLY"
    with pytest.raises(InputError, match="93 days"):
        check_granularity("DAILY", long)
    with pytest.raises(InputError, match="DAILY or MONTHLY"):
        check_granularity("HOURLY", short)
