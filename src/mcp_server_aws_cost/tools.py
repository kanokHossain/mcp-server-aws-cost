"""Cost analysis logic behind each MCP tool.

Every public method returns a compact, JSON-serializable dict. Amounts are
rounded to two decimals and labelled with the currency Cost Explorer reports.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from .aws import CostClient
from .config import normalize_metric
from .dates import (
    DateRange,
    InputError,
    add_months,
    check_granularity,
    first_of_month,
    last_of_month,
    month_to_date,
    parse_date,
    previous_full_month,
    resolve_range,
    utc_today,
)

GROUP_DIMENSIONS = ("SERVICE", "LINKED_ACCOUNT", "REGION", "USAGE_TYPE", "INSTANCE_TYPE")
CENT = Decimal("0.01")
NEGLIGIBLE = 0.005  # amounts that round to 0.00 are dropped from group lists


def money(value: float) -> float:
    """Round half up to cents, as people expect for currency (avoids float artefacts)."""
    rounded = float(Decimal(repr(value)).quantize(CENT, rounding=ROUND_HALF_UP))
    return 0.0 if rounded == 0 else rounded  # avoid "-0.0"


def pct(part: float, whole: float) -> float | None:
    if whole == 0:
        return None
    return round(part / whole * 100, 1)


def fmt(value: float, currency: str) -> str:
    return f"{value:,.2f} {currency}"


def signed(value: float, currency: str) -> str:
    sign = "+" if value >= 0 else "-"
    return f"{sign}{abs(value):,.2f} {currency}"


def check_top_n(top_n: int, upper: int = 50) -> int:
    if not 1 <= top_n <= upper:
        raise InputError(f"top_n must be between 1 and {upper}")
    return top_n


class CostTools:
    def __init__(self, client: CostClient, today: Callable[[], date] = utc_today) -> None:
        self.client = client
        self.settings = client.settings
        self._today = today

    # ---------------------------------------------------------------- helpers

    def _metric(self, metric: str | None) -> str:
        return normalize_metric(metric) if metric else self.settings.metric

    def _amount(self, metrics: dict[str, Any], metric: str) -> tuple[float, str]:
        entry = metrics.get(metric) or {}
        return float(entry.get("Amount") or 0), entry.get("Unit") or self.settings.currency

    def _totals_by_period(self, results: list[dict[str, Any]], metric: str) -> tuple[list, str]:
        """Return ``[(start, end_inclusive, total, estimated, {group: amount})]`` and currency."""
        currency = self.settings.currency
        periods = []
        for item in results:
            groups: dict[str, float] = {}
            total = 0.0
            if item.get("Groups"):
                for group in item["Groups"]:
                    amount, currency = self._amount(group.get("Metrics", {}), metric)
                    key = "|".join(group.get("Keys", [])) or "(none)"
                    groups[key] = groups.get(key, 0.0) + amount
                    total += amount
            else:
                total, currency = self._amount(item.get("Total", {}), metric)
            start = item["TimePeriod"]["Start"]
            end = (date.fromisoformat(item["TimePeriod"]["End"]) - timedelta(days=1)).isoformat()
            periods.append((start, end, total, bool(item.get("Estimated")), groups))
        return periods, currency

    def _sum_groups(self, periods: list) -> dict[str, float]:
        totals: dict[str, float] = {}
        for *_, groups in periods:
            for key, amount in groups.items():
                totals[key] = totals.get(key, 0.0) + amount
        return totals

    def _query_groups(
        self, period: DateRange, metric: str, group_by: list[dict[str, str]], granularity="MONTHLY"
    ) -> tuple[list, str, dict[str, str]]:
        response = self.client.get_cost_and_usage(
            period.to_ce(), granularity, metric, group_by=group_by
        )
        periods, currency = self._totals_by_period(response["ResultsByTime"], metric)
        names = {
            attr["Value"]: attr.get("Attributes", {}).get("description", "")
            for attr in response.get("DimensionValueAttributes", [])
        }
        return periods, currency, names

    @staticmethod
    def _rank(totals: dict[str, float], top_n: int, label: Callable[[str], str] = str) -> list:
        grand_total = sum(totals.values())
        ranked = sorted(
            ((k, v) for k, v in totals.items() if abs(v) >= NEGLIGIBLE),
            key=lambda kv: kv[1],
            reverse=True,
        )
        rows = [
            {"name": label(k), "amount": money(v), "share_pct": pct(v, grand_total)}
            for k, v in ranked[:top_n]
        ]
        rest = ranked[top_n:]
        if rest:
            other = sum(v for _, v in rest)
            rows.append(
                {
                    "name": f"Other ({len(rest)} more)",
                    "amount": money(other),
                    "share_pct": pct(other, grand_total),
                }
            )
        return rows

    def _finish(self, result: dict[str, Any], requests_before: int) -> dict[str, Any]:
        result["cost_explorer_requests"] = self.client.billable_requests - requests_before
        return result

    # ------------------------------------------------------- grouped breakdowns

    def _breakdown(
        self,
        kind: str,
        group_by: list[dict[str, str]],
        label: Callable[[str, dict[str, str]], str],
        start_date: str | None,
        end_date: str | None,
        granularity: str,
        metric: str | None,
        top_n: int,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        before = self.client.billable_requests
        metric_name = self._metric(metric)
        period = resolve_range(start_date, end_date, self._today())
        granularity = check_granularity(granularity, period)
        top_n = check_top_n(top_n)

        periods, currency, names = self._query_groups(period, metric_name, group_by, granularity)
        totals = self._sum_groups(periods)
        total = sum(p[2] for p in periods)
        rows = self._rank(totals, top_n, lambda key: label(key, names))

        result: dict[str, Any] = {
            "period": period.as_dict(),
            "granularity": granularity,
            "metric": metric_name,
            "currency": currency,
            "total": money(total),
            kind: rows,
        }
        if extra:
            result.update(extra)
        if any(p[3] for p in periods):
            result["note"] = "Includes estimated (not yet final) costs for recent days."
        if len(periods) > 1:
            result["by_period"] = [
                {
                    "start": start,
                    "end": end,
                    "total": money(subtotal),
                    "top": [
                        {"name": label(k, names), "amount": money(v)}
                        for k, v in sorted(groups.items(), key=lambda kv: kv[1], reverse=True)[:3]
                        if abs(v) >= NEGLIGIBLE
                    ],
                }
                for start, end, subtotal, _, groups in periods
            ]
        leader = f"; largest: {rows[0]['name']} {fmt(rows[0]['amount'], currency)}" if rows else ""
        result["summary"] = (
            f"{metric_name} from {period.start} to {period.end}: {fmt(total, currency)}{leader}."
        )
        return self._finish(result, before)

    def cost_by_service(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
        granularity: str = "MONTHLY",
        metric: str | None = None,
        top_n: int = 10,
    ) -> dict[str, Any]:
        return self._breakdown(
            "services",
            [{"Type": "DIMENSION", "Key": "SERVICE"}],
            lambda key, _: key,
            start_date,
            end_date,
            granularity,
            metric,
            top_n,
        )

    def cost_by_account(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
        granularity: str = "MONTHLY",
        metric: str | None = None,
        top_n: int = 10,
    ) -> dict[str, Any]:
        def label(key: str, names: dict[str, str]) -> str:
            name = names.get(key)
            return f"{name} ({key})" if name else key

        return self._breakdown(
            "accounts",
            [{"Type": "DIMENSION", "Key": "LINKED_ACCOUNT"}],
            label,
            start_date,
            end_date,
            granularity,
            metric,
            top_n,
        )

    def cost_by_tag(
        self,
        tag_key: str,
        start_date: str | None = None,
        end_date: str | None = None,
        granularity: str = "MONTHLY",
        metric: str | None = None,
        top_n: int = 10,
    ) -> dict[str, Any]:
        tag_key = tag_key.strip()
        if not tag_key or len(tag_key) > 128:
            raise InputError("tag_key must be a non-empty cost allocation tag key")

        def label(key: str, _: dict[str, str]) -> str:
            # Cost Explorer returns "<key>$<value>"; an empty value means untagged.
            value = key.split("$", 1)[1] if "$" in key else key
            return value or "(untagged)"

        return self._breakdown(
            "values",
            [{"Type": "TAG", "Key": tag_key}],
            label,
            start_date,
            end_date,
            granularity,
            metric,
            top_n,
            extra={"tag_key": tag_key},
        )

    # ---------------------------------------------------------- month to date

    def compare_month_to_date(self, metric: str | None = None, top_n: int = 5) -> dict[str, Any]:
        before = self.client.billable_requests
        metric_name = self._metric(metric)
        top_n = check_top_n(top_n, 20)
        today = self._today()

        mtd = month_to_date(today)
        last_full = previous_full_month(today)
        same_end = min(add_months(today, -1), last_full.end)
        last_same = DateRange(last_full.start, same_end)
        by_service = [{"Type": "DIMENSION", "Key": "SERVICE"}]

        # Query 1: last month + this month to date, monthly, by service.
        periods, currency, _ = self._query_groups(
            DateRange(last_full.start, mtd.end), metric_name, by_service
        )
        last_full_total = sum(p[2] for p in periods if p[0] < mtd.start.isoformat())
        mtd_periods = [p for p in periods if p[0] >= mtd.start.isoformat()]
        mtd_groups = self._sum_groups(mtd_periods)
        mtd_total = sum(p[2] for p in mtd_periods)

        # Query 2: the same days of last month, by service.
        same_periods, _, _ = self._query_groups(last_same, metric_name, by_service)
        same_groups = self._sum_groups(same_periods)
        same_total = sum(p[2] for p in same_periods)

        deltas = _deltas(same_groups, mtd_groups)
        change = mtd_total - same_total
        result = {
            "metric": metric_name,
            "currency": currency,
            "month_to_date": {**mtd.as_dict(), "total": money(mtd_total)},
            "last_month_same_period": {**last_same.as_dict(), "total": money(same_total)},
            "last_month_full": {**last_full.as_dict(), "total": money(last_full_total)},
            "change": {"amount": money(change), "pct": pct(change, same_total)},
            "top_increases": [d for d in deltas if d["change"] > 0][:top_n],
            "top_decreases": sorted(
                (d for d in deltas if d["change"] < 0), key=lambda d: d["change"]
            )[:top_n],
            "note": "Cost data for the most recent day is usually incomplete.",
            "summary": (
                f"Month to date ({mtd.start} to {mtd.end}): {fmt(mtd_total, currency)} vs "
                f"{fmt(same_total, currency)} for {last_same.start} to {last_same.end} "
                f"({signed(change, currency)}). "
                f"Last month in full: {fmt(last_full_total, currency)}."
            ),
        }
        return self._finish(result, before)

    # --------------------------------------------------------------- forecast

    def forecast_month_end(
        self, metric: str | None = None, prediction_interval_level: int = 80
    ) -> dict[str, Any]:
        before = self.client.billable_requests
        metric_name = self._metric(metric)
        if not 51 <= prediction_interval_level <= 99:
            raise InputError("prediction_interval_level must be between 51 and 99")
        today = self._today()
        month_start = first_of_month(today)
        month_end = last_of_month(today)
        last_full = previous_full_month(today)

        # Actual spend: last month in full plus this month up to yesterday (one query).
        actual_range = DateRange(last_full.start, max(today - timedelta(days=1), last_full.start))
        periods, currency, _ = self._query_groups(actual_range, metric_name, [])
        last_month_total = sum(p[2] for p in periods if p[0] < month_start.isoformat())
        actual_to_date = sum(p[2] for p in periods if p[0] >= month_start.isoformat())

        remaining = DateRange(today, month_end)
        forecast = self.client.get_cost_forecast(
            remaining.to_ce(), metric_name, "MONTHLY", prediction_interval_level
        )
        mean = float(forecast["Total"].get("Amount") or 0)
        currency = forecast["Total"].get("Unit") or currency
        lower = sum(
            float(r.get("PredictionIntervalLowerBound") or 0)
            for r in forecast["ForecastResultsByTime"]
        )
        upper = sum(
            float(r.get("PredictionIntervalUpperBound") or 0)
            for r in forecast["ForecastResultsByTime"]
        )

        projected = actual_to_date + mean
        actual = {"start": month_start.isoformat(), "end": None, "amount": money(actual_to_date)}
        if today > month_start:
            actual["end"] = (today - timedelta(days=1)).isoformat()
        result = {
            "month": month_start.strftime("%Y-%m"),
            "metric": metric_name,
            "currency": currency,
            "actual_to_date": actual,
            "forecast_remaining": {
                **remaining.as_dict(),
                "mean": money(mean),
                "lower": money(lower),
                "upper": money(upper),
            },
            "projected_month_total": {
                "mean": money(projected),
                "lower": money(actual_to_date + lower),
                "upper": money(actual_to_date + upper),
            },
            "prediction_interval_level": prediction_interval_level,
            "last_month_total": money(last_month_total),
            "projected_change_vs_last_month_pct": pct(
                projected - last_month_total, last_month_total
            ),
            "summary": (
                f"Projected {month_start:%Y-%m} total: {fmt(projected, currency)} "
                f"({prediction_interval_level}% interval "
                f"{fmt(actual_to_date + lower, currency)} to "
                f"{fmt(actual_to_date + upper, currency)}); "
                f"spent so far {fmt(actual_to_date, currency)}; "
                f"last month {fmt(last_month_total, currency)}."
            ),
        }
        return self._finish(result, before)

    # ------------------------------------------------------------ top changes

    def top_cost_changes(
        self,
        base_start: str | None = None,
        base_end: str | None = None,
        compare_start: str | None = None,
        compare_end: str | None = None,
        group_by: str = "SERVICE",
        metric: str | None = None,
        top_n: int = 10,
    ) -> dict[str, Any]:
        before = self.client.billable_requests
        metric_name = self._metric(metric)
        top_n = check_top_n(top_n)
        today = self._today()
        dimension = group_by.strip().upper()
        if dimension not in GROUP_DIMENSIONS:
            raise InputError(f"group_by must be one of: {', '.join(GROUP_DIMENSIONS)}")

        if (base_start is None) != (base_end is None):
            raise InputError("Provide both base_start and base_end, or neither")
        if (compare_start is None) != (compare_end is None):
            raise InputError("Provide both compare_start and compare_end, or neither")

        if compare_start and compare_end:
            compare = _explicit_range(compare_start, compare_end, today, "compare")
        else:
            compare = previous_full_month(today)
        if base_start and base_end:
            base = _explicit_range(base_start, base_end, today, "base")
        elif compare_start:
            base = DateRange(
                compare.start - timedelta(days=compare.days), compare.start - timedelta(days=1)
            )
        else:
            base = previous_full_month(compare.start)

        grouping = [{"Type": "DIMENSION", "Key": dimension}]
        base_periods, currency, names = self._query_groups(base, metric_name, grouping)
        compare_periods, currency, names2 = self._query_groups(compare, metric_name, grouping)
        names.update(names2)

        def label(key: str) -> str:
            name = names.get(key)
            return f"{name} ({key})" if name else key

        base_groups = self._sum_groups(base_periods)
        compare_groups = self._sum_groups(compare_periods)
        base_total = sum(p[2] for p in base_periods)
        compare_total = sum(p[2] for p in compare_periods)
        deltas = _deltas(base_groups, compare_groups, label)
        change = compare_total - base_total

        result = {
            "group_by": dimension,
            "metric": metric_name,
            "currency": currency,
            "base": {**base.as_dict(), "days": base.days, "total": money(base_total)},
            "compare": {**compare.as_dict(), "days": compare.days, "total": money(compare_total)},
            "change": {"amount": money(change), "pct": pct(change, base_total)},
            "biggest_increases": [d for d in deltas if d["change"] > 0][:top_n],
            "biggest_decreases": sorted(
                (d for d in deltas if d["change"] < 0), key=lambda d: d["change"]
            )[:top_n],
            "top_drivers": self._rank(compare_groups, top_n, label),
        }
        if base.days != compare.days:
            result["note"] = "Periods have different lengths; compare daily averages with care."
        top = result["biggest_increases"][0] if result["biggest_increases"] else None
        driver = ""
        if top:
            driver = f" Biggest increase: {top['name']} ({signed(top['change'], currency)})."
        result["summary"] = (
            f"{compare.start} to {compare.end}: {fmt(compare_total, currency)} vs "
            f"{fmt(base_total, currency)} for {base.start} to {base.end} "
            f"({signed(change, currency)}).{driver}"
        )
        return self._finish(result, before)

    # -------------------------------------------------------------- anomalies

    def cost_anomalies(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
        min_impact: float = 0.0,
        max_results: int = 20,
    ) -> dict[str, Any]:
        before = self.client.billable_requests
        today = self._today()
        if not 1 <= max_results <= 100:
            raise InputError("max_results must be between 1 and 100")
        if min_impact < 0:
            raise InputError("min_impact must be zero or positive")
        period = resolve_range(
            start_date, end_date, today, default=DateRange(today - timedelta(days=30), today)
        )

        raw = self.client.get_anomalies(
            period.start.isoformat(), period.end.isoformat(), min_impact, max_results
        )
        anomalies = []
        for item in raw:
            impact = item.get("Impact", {})
            causes = []
            for cause in item.get("RootCauses", []):
                entry = {
                    "service": cause.get("Service"),
                    "region": cause.get("Region"),
                    "account": cause.get("LinkedAccount"),
                    "account_name": cause.get("LinkedAccountName"),
                    "usage_type": cause.get("UsageType"),
                }
                contribution = cause.get("Impact", {}).get("Contribution")
                if contribution is not None:
                    entry["contribution"] = money(float(contribution))
                causes.append({k: v for k, v in entry.items() if v is not None})
            anomalies.append(
                {
                    "id": item.get("AnomalyId"),
                    "start": item.get("AnomalyStartDate"),
                    "end": item.get("AnomalyEndDate"),
                    "dimension": item.get("DimensionValue"),
                    "total_impact": money(float(impact.get("TotalImpact") or 0)),
                    "impact_pct": impact.get("TotalImpactPercentage"),
                    "actual_spend": money(float(impact.get("TotalActualSpend") or 0)),
                    "expected_spend": money(float(impact.get("TotalExpectedSpend") or 0)),
                    "max_score": item.get("AnomalyScore", {}).get("MaxScore"),
                    "root_causes": causes,
                    "feedback": item.get("Feedback"),
                }
            )
        anomalies.sort(key=lambda a: a["total_impact"], reverse=True)
        total_impact = sum(a["total_impact"] for a in anomalies)
        currency = self.settings.currency
        result = {
            "period": period.as_dict(),
            "currency": currency,
            "count": len(anomalies),
            "total_impact": money(total_impact),
            "anomalies": anomalies,
            "summary": (
                f"{len(anomalies)} cost anomalies between {period.start} and {period.end}"
                + (f", total impact {fmt(total_impact, currency)}." if anomalies else ".")
            ),
        }
        if not anomalies:
            result["note"] = (
                "No anomalies found. Cost Anomaly Detection only reports anomalies for "
                "monitors configured in this account."
            )
        return self._finish(result, before)

    # ---------------------------------------------------------------- budgets

    def budgets_status(self) -> dict[str, Any]:
        before = self.client.billable_requests
        account_id = self.client.get_account_id()
        budgets = []
        for item in self.client.describe_budgets(account_id):
            limit_info = item.get("BudgetLimit") or {}
            spend = item.get("CalculatedSpend") or {}
            actual_info = spend.get("ActualSpend") or {}
            forecast_info = spend.get("ForecastedSpend") or {}
            unit = limit_info.get("Unit") or actual_info.get("Unit") or self.settings.currency
            limit = float(limit_info["Amount"]) if limit_info.get("Amount") else None
            actual = float(actual_info.get("Amount") or 0)
            forecasted = float(forecast_info["Amount"]) if forecast_info.get("Amount") else None

            if limit is None:
                status = "NO_LIMIT"
            elif actual >= limit:
                status = "OVER_BUDGET"
            elif forecasted is not None and forecasted >= limit:
                status = "FORECAST_OVER"
            else:
                status = "OK"
            budgets.append(
                {
                    "name": item.get("BudgetName"),
                    "type": item.get("BudgetType"),
                    "time_unit": item.get("TimeUnit"),
                    "unit": unit,
                    "limit": money(limit) if limit is not None else None,
                    "actual": money(actual),
                    "forecasted": money(forecasted) if forecasted is not None else None,
                    "used_pct": pct(actual, limit) if limit else None,
                    "forecast_pct": pct(forecasted, limit)
                    if limit and forecasted is not None
                    else None,
                    "status": status,
                }
            )
        order = {"OVER_BUDGET": 0, "FORECAST_OVER": 1, "OK": 2, "NO_LIMIT": 3}
        budgets.sort(key=lambda b: (order[b["status"]], -(b["used_pct"] or 0)))
        counts = {s: sum(1 for b in budgets if b["status"] == s) for s in order}
        result = {
            "account_id": account_id,
            "count": len(budgets),
            "over_budget": counts["OVER_BUDGET"],
            "forecast_over": counts["FORECAST_OVER"],
            "budgets": budgets,
            "summary": (
                f"{len(budgets)} budgets: {counts['OVER_BUDGET']} over budget, "
                f"{counts['FORECAST_OVER']} forecast to exceed, {counts['OK']} on track."
                if budgets
                else "No budgets are defined for this account."
            ),
        }
        return self._finish(result, before)


def _explicit_range(start: str, end: str, today: date, name: str) -> DateRange:
    start_day = parse_date(start, f"{name}_start")
    end_day = parse_date(end, f"{name}_end")
    if start_day > end_day:
        raise InputError(f"{name}_start must be on or before {name}_end")
    if start_day > today:
        raise InputError(f"{name}_start is in the future")
    return DateRange(start_day, min(end_day, today))


def _deltas(
    base: dict[str, float],
    compare: dict[str, float],
    label: Callable[[str], str] = str,
) -> list[dict[str, Any]]:
    rows = []
    for key in set(base) | set(compare):
        before = base.get(key, 0.0)
        after = compare.get(key, 0.0)
        change = after - before
        if abs(change) < NEGLIGIBLE:
            continue
        rows.append(
            {
                "name": label(key),
                "before": money(before),
                "after": money(after),
                "change": money(change),
                "change_pct": pct(change, before),
            }
        )
    rows.sort(key=lambda r: r["change"], reverse=True)
    return rows
