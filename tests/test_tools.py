from datetime import date

import pytest

from conftest import ce_response, make_stubbed, period
from mcp_server_aws_cost.aws import AwsCostError
from mcp_server_aws_cost.dates import InputError

BY_SERVICE = [{"Type": "DIMENSION", "Key": "SERVICE"}]


def expect_cost(aws, response, start, end, granularity="MONTHLY", group_by=None, **extra):
    params = {
        "TimePeriod": {"Start": start, "End": end},
        "Granularity": granularity,
        "Metrics": [extra.pop("metric", "UnblendedCost")],
    }
    if group_by:
        params["GroupBy"] = group_by
    params.update(extra)
    aws.ce.add_response("get_cost_and_usage", response, params)


# --------------------------------------------------------------- cost by service


def test_cost_by_service_defaults_to_month_to_date_and_ranks(aws):
    groups = {f"Service {i}": float(i) for i in range(1, 13)}
    groups["Tiny"] = 0.001
    expect_cost(
        aws,
        ce_response(period("2026-12-01", "2026-12-10", groups, estimated=True)),
        "2026-12-01",
        "2026-12-10",
        group_by=BY_SERVICE,
    )

    result = aws.tools.cost_by_service(top_n=3)

    assert result["period"] == {"start": "2026-12-01", "end": "2026-12-09"}
    assert result["currency"] == "USD"
    assert result["total"] == 78.0
    assert [row["name"] for row in result["services"]] == [
        "Service 12",
        "Service 11",
        "Service 10",
        "Other (9 more)",
    ]
    assert result["services"][0] == {"name": "Service 12", "amount": 12.0, "share_pct": 15.4}
    assert result["services"][-1]["amount"] == 45.0
    assert "by_period" not in result
    assert "estimated" in result["note"]
    assert result["cost_explorer_requests"] == 1
    assert result["summary"].startswith("UnblendedCost from 2026-12-01 to 2026-12-09: 78.00 USD")


def test_repeated_query_is_served_from_cache(aws):
    expect_cost(
        aws,
        ce_response(period("2026-11-01", "2026-12-01", {"Amazon EC2": 10.0})),
        "2026-11-01",
        "2026-12-01",
        group_by=BY_SERVICE,
    )
    first = aws.tools.cost_by_service("2026-11-01", "2026-11-30")
    second = aws.tools.cost_by_service("2026-11-01", "2026-11-30")

    assert first["cost_explorer_requests"] == 1
    assert second["cost_explorer_requests"] == 0
    assert second["total"] == first["total"] == 10.0
    assert aws.client.cache.hits == 1


def test_cache_disabled_calls_aws_every_time():
    aws, stubbers = make_stubbed(cache_ttl=0)
    for _ in range(2):
        expect_cost(
            aws,
            ce_response(period("2026-11-01", "2026-12-01", {"Amazon S3": 1.0})),
            "2026-11-01",
            "2026-12-01",
            group_by=BY_SERVICE,
        )
    aws.tools.cost_by_service("2026-11-01", "2026-11-30")
    assert aws.tools.cost_by_service("2026-11-01", "2026-11-30")["cost_explorer_requests"] == 1
    stubbers[0].assert_no_pending_responses()


def test_pagination_is_followed(aws):
    expect_cost(
        aws,
        {
            "ResultsByTime": [period("2026-10-01", "2026-11-01", {"Amazon EC2": 5.0})],
            "NextPageToken": "page-2",
        },
        "2026-10-01",
        "2026-12-01",
        group_by=BY_SERVICE,
    )
    expect_cost(
        aws,
        ce_response(period("2026-11-01", "2026-12-01", {"Amazon EC2": 7.0})),
        "2026-10-01",
        "2026-12-01",
        group_by=BY_SERVICE,
        NextPageToken="page-2",
    )

    result = aws.tools.cost_by_service("2026-10-01", "2026-11-30")

    assert result["total"] == 12.0
    assert result["cost_explorer_requests"] == 2
    assert [p["total"] for p in result["by_period"]] == [5.0, 7.0]
    assert result["by_period"][0] == {
        "start": "2026-10-01",
        "end": "2026-10-31",
        "total": 5.0,
        "top": [{"name": "Amazon EC2", "amount": 5.0}],
    }


def test_daily_granularity_and_metric_override(aws):
    expect_cost(
        aws,
        ce_response(
            period("2026-12-07", "2026-12-08", {"AWS Lambda": 1.234}, metric="AmortizedCost"),
            period("2026-12-08", "2026-12-09", {"AWS Lambda": 2.0}, metric="AmortizedCost"),
        ),
        "2026-12-07",
        "2026-12-09",
        granularity="DAILY",
        group_by=BY_SERVICE,
        metric="AmortizedCost",
    )

    result = aws.tools.cost_by_service("2026-12-07", "2026-12-08", "DAILY", "AmortizedCost")

    assert result["metric"] == "AmortizedCost"
    assert result["granularity"] == "DAILY"
    assert result["total"] == 3.23
    assert len(result["by_period"]) == 2


# ------------------------------------------------------------- account and tag


def test_cost_by_account_uses_account_names(aws):
    expect_cost(
        aws,
        ce_response(
            period("2026-12-01", "2026-12-10", {"111111111111": 40.0, "222222222222": 10.0}),
            DimensionValueAttributes=[
                {"Value": "111111111111", "Attributes": {"description": "Production"}}
            ],
        ),
        "2026-12-01",
        "2026-12-10",
        group_by=[{"Type": "DIMENSION", "Key": "LINKED_ACCOUNT"}],
    )

    result = aws.tools.cost_by_account()

    assert result["accounts"] == [
        {"name": "Production (111111111111)", "amount": 40.0, "share_pct": 80.0},
        {"name": "222222222222", "amount": 10.0, "share_pct": 20.0},
    ]


def test_cost_by_tag_labels_untagged_spend(aws):
    expect_cost(
        aws,
        ce_response(
            period("2026-11-01", "2026-12-01", {"Environment$prod": 30.0, "Environment$": 10.0})
        ),
        "2026-11-01",
        "2026-12-01",
        group_by=[{"Type": "TAG", "Key": "Environment"}],
    )

    result = aws.tools.cost_by_tag(" Environment ", "2026-11-01", "2026-11-30")

    assert result["tag_key"] == "Environment"
    assert [v["name"] for v in result["values"]] == ["prod", "(untagged)"]


def test_cost_by_tag_requires_key(aws):
    with pytest.raises(InputError, match="tag_key"):
        aws.tools.cost_by_tag("  ")


# --------------------------------------------------------------- month to date


def test_compare_month_to_date(aws):
    expect_cost(
        aws,
        ce_response(
            period("2026-11-01", "2026-12-01", {"Amazon EC2": 300.0, "Amazon S3": 30.0}),
            period("2026-12-01", "2026-12-10", {"Amazon EC2": 120.0, "Amazon S3": 5.0}),
        ),
        "2026-11-01",
        "2026-12-10",
        group_by=BY_SERVICE,
    )
    expect_cost(
        aws,
        ce_response(period("2026-11-01", "2026-11-10", {"Amazon EC2": 90.0, "Amazon S3": 10.0})),
        "2026-11-01",
        "2026-11-10",
        group_by=BY_SERVICE,
    )

    result = aws.tools.compare_month_to_date()

    assert result["month_to_date"] == {"start": "2026-12-01", "end": "2026-12-09", "total": 125.0}
    assert result["last_month_same_period"]["total"] == 100.0
    assert result["last_month_full"] == {"start": "2026-11-01", "end": "2026-11-30", "total": 330.0}
    assert result["change"] == {"amount": 25.0, "pct": 25.0}
    assert result["top_increases"][0]["name"] == "Amazon EC2"
    assert result["top_increases"][0]["change"] == 30.0
    assert result["top_decreases"][0] == {
        "name": "Amazon S3",
        "before": 10.0,
        "after": 5.0,
        "change": -5.0,
        "change_pct": -50.0,
    }
    assert result["cost_explorer_requests"] == 2
    assert "+25.00 USD" in result["summary"]


def test_compare_month_to_date_clamps_short_previous_month():
    aws, _ = make_stubbed(today=date(2026, 3, 31))
    expect_cost(
        aws,
        ce_response(period("2026-02-01", "2026-03-01", total=10.0)),
        "2026-02-01",
        "2026-04-01",
        group_by=BY_SERVICE,
    )
    expect_cost(
        aws,
        ce_response(period("2026-02-01", "2026-03-01", total=10.0)),
        "2026-02-01",
        "2026-03-01",
        group_by=BY_SERVICE,
    )
    result = aws.tools.compare_month_to_date()
    assert result["last_month_same_period"]["end"] == "2026-02-28"


# -------------------------------------------------------------------- forecast


def test_forecast_month_end(aws):
    expect_cost(
        aws,
        ce_response(
            period("2026-11-01", "2026-12-01", total=300.0),
            period("2026-12-01", "2026-12-09", total=80.0),
        ),
        "2026-11-01",
        "2026-12-09",
    )
    aws.ce.add_response(
        "get_cost_forecast",
        {
            "Total": {"Amount": "230.0", "Unit": "USD"},
            "ForecastResultsByTime": [
                {
                    "TimePeriod": {"Start": "2026-12-09", "End": "2027-01-01"},
                    "MeanValue": "230.0",
                    "PredictionIntervalLowerBound": "200.0",
                    "PredictionIntervalUpperBound": "260.0",
                }
            ],
        },
        {
            "TimePeriod": {"Start": "2026-12-09", "End": "2027-01-01"},
            "Metric": "UNBLENDED_COST",
            "Granularity": "MONTHLY",
            "PredictionIntervalLevel": 80,
        },
    )

    result = aws.tools.forecast_month_end()

    assert result["month"] == "2026-12"
    assert result["actual_to_date"] == {"start": "2026-12-01", "end": "2026-12-08", "amount": 80.0}
    assert result["projected_month_total"] == {"mean": 310.0, "lower": 280.0, "upper": 340.0}
    assert result["last_month_total"] == 300.0
    assert result["projected_change_vs_last_month_pct"] == 3.3
    assert result["cost_explorer_requests"] == 2


def test_forecast_on_first_day_of_month():
    aws, _ = make_stubbed(today=date(2026, 12, 1))
    expect_cost(
        aws, ce_response(period("2026-11-01", "2026-12-01", total=50.0)), "2026-11-01", "2026-12-01"
    )
    aws.ce.add_response(
        "get_cost_forecast",
        {"Total": {"Amount": "60", "Unit": "USD"}, "ForecastResultsByTime": []},
    )
    result = aws.tools.forecast_month_end()
    assert result["actual_to_date"] == {"start": "2026-12-01", "end": None, "amount": 0.0}
    assert result["projected_month_total"]["mean"] == 60.0
    assert result["last_month_total"] == 50.0


def test_forecast_rejects_bad_interval(aws):
    with pytest.raises(InputError, match="prediction_interval_level"):
        aws.tools.forecast_month_end(prediction_interval_level=100)


# ------------------------------------------------------------------ top changes


def test_top_cost_changes_defaults_to_last_two_full_months(aws):
    expect_cost(
        aws,
        ce_response(period("2026-10-01", "2026-11-01", {"Amazon EC2": 100.0, "Amazon RDS": 50.0})),
        "2026-10-01",
        "2026-11-01",
        group_by=BY_SERVICE,
    )
    expect_cost(
        aws,
        ce_response(
            period(
                "2026-11-01",
                "2026-12-01",
                {"Amazon EC2": 160.0, "Amazon RDS": 20.0, "Amazon Bedrock": 15.0},
            )
        ),
        "2026-11-01",
        "2026-12-01",
        group_by=BY_SERVICE,
    )

    result = aws.tools.top_cost_changes()

    assert result["base"] == {
        "start": "2026-10-01",
        "end": "2026-10-31",
        "days": 31,
        "total": 150.0,
    }
    assert result["compare"]["total"] == 195.0
    assert result["change"] == {"amount": 45.0, "pct": 30.0}
    assert [d["name"] for d in result["biggest_increases"]] == ["Amazon EC2", "Amazon Bedrock"]
    assert result["biggest_increases"][1]["change_pct"] is None  # new service
    assert result["biggest_decreases"][0]["name"] == "Amazon RDS"
    assert result["top_drivers"][0] == {"name": "Amazon EC2", "amount": 160.0, "share_pct": 82.1}
    assert "note" in result  # 31 vs 30 days
    assert "Biggest increase: Amazon EC2 (+60.00 USD)" in result["summary"]


def test_top_cost_changes_with_only_compare_period(aws):
    week = {"Amazon EC2": 1.0}
    expect_cost(
        aws,
        ce_response(period("2026-11-24", "2026-12-01", week)),
        "2026-11-24",
        "2026-12-01",
        group_by=[{"Type": "DIMENSION", "Key": "REGION"}],
    )
    expect_cost(
        aws,
        ce_response(period("2026-12-01", "2026-12-08", week)),
        "2026-12-01",
        "2026-12-08",
        group_by=[{"Type": "DIMENSION", "Key": "REGION"}],
    )
    result = aws.tools.top_cost_changes(
        compare_start="2026-12-01", compare_end="2026-12-07", group_by="region"
    )
    assert result["base"]["start"] == "2026-11-24"
    assert result["base"]["end"] == "2026-11-30"
    assert result["biggest_increases"] == []
    assert "note" not in result


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"base_start": "2026-10-01"}, "both base_start and base_end"),
        ({"compare_end": "2026-10-01"}, "both compare_start and compare_end"),
        ({"group_by": "COLOR"}, "group_by must be one of"),
        ({"compare_start": "2026-11-10", "compare_end": "2026-11-01"}, "on or before"),
    ],
)
def test_top_cost_changes_validation(aws, kwargs, message):
    with pytest.raises(InputError, match=message):
        aws.tools.top_cost_changes(**kwargs)


# -------------------------------------------------------------------- anomalies


def test_cost_anomalies(aws):
    aws.ce.add_response(
        "get_anomalies",
        {
            "Anomalies": [
                {
                    "AnomalyId": "a-small",
                    "AnomalyStartDate": "2026-12-01",
                    "AnomalyEndDate": "2026-12-02",
                    "DimensionValue": "Amazon S3",
                    "AnomalyScore": {"MaxScore": 0.4, "CurrentScore": 0.1},
                    "Impact": {"MaxImpact": 5.0, "TotalImpact": 12.5},
                    "MonitorArn": "arn:aws:ce::111111111111:anomalymonitor/m1",
                },
                {
                    "AnomalyId": "a-big",
                    "AnomalyStartDate": "2026-12-05",
                    "DimensionValue": "Amazon EC2",
                    "RootCauses": [
                        {
                            "Service": "Amazon Elastic Compute Cloud - Compute",
                            "Region": "eu-central-1",
                            "LinkedAccount": "111111111111",
                            "UsageType": "BoxUsage:g5.xlarge",
                            "Impact": {"Contribution": 140.257},
                        }
                    ],
                    "AnomalyScore": {"MaxScore": 0.9, "CurrentScore": 0.9},
                    "Impact": {
                        "MaxImpact": 60.0,
                        "TotalImpact": 150.0,
                        "TotalActualSpend": 170.0,
                        "TotalExpectedSpend": 20.0,
                        "TotalImpactPercentage": 750.0,
                    },
                    "MonitorArn": "arn:aws:ce::111111111111:anomalymonitor/m1",
                    "Feedback": "YES",
                },
            ]
        },
        {
            "DateInterval": {"StartDate": "2026-11-09", "EndDate": "2026-12-09"},
            "MaxResults": 20,
            "TotalImpact": {"NumericOperator": "GREATER_THAN_OR_EQUAL", "StartValue": 10.0},
        },
    )

    result = aws.tools.cost_anomalies(min_impact=10)

    assert result["count"] == 2
    assert result["total_impact"] == 162.5
    big = result["anomalies"][0]
    assert big["id"] == "a-big"
    assert big["root_causes"] == [
        {
            "service": "Amazon Elastic Compute Cloud - Compute",
            "region": "eu-central-1",
            "account": "111111111111",
            "usage_type": "BoxUsage:g5.xlarge",
            "contribution": 140.26,
        }
    ]
    assert big["impact_pct"] == 750.0
    assert result["anomalies"][1]["root_causes"] == []


def test_no_anomalies_adds_note(aws):
    aws.ce.add_response("get_anomalies", {"Anomalies": []})
    result = aws.tools.cost_anomalies("2026-11-01", "2026-11-30")
    assert result["count"] == 0
    assert "monitors" in result["note"]


def test_anomalies_validation(aws):
    with pytest.raises(InputError, match="max_results"):
        aws.tools.cost_anomalies(max_results=0)


# ---------------------------------------------------------------------- budgets


def budget(name, limit, actual, forecast=None):
    item = {
        "BudgetName": name,
        "BudgetLimit": {"Amount": str(limit), "Unit": "USD"},
        "TimeUnit": "MONTHLY",
        "BudgetType": "COST",
        "CalculatedSpend": {"ActualSpend": {"Amount": str(actual), "Unit": "USD"}},
    }
    if forecast is not None:
        item["CalculatedSpend"]["ForecastedSpend"] = {"Amount": str(forecast), "Unit": "USD"}
    return item


def test_budgets_status(aws):
    aws.sts.add_response(
        "get_caller_identity",
        {"Account": "111111111111", "Arn": "arn:aws:iam::111111111111:user/x", "UserId": "X"},
    )
    aws.budgets.add_response(
        "describe_budgets",
        {"Budgets": [budget("ok", 100, 20, 60)], "NextToken": "t2"},
        {"AccountId": "111111111111", "MaxResults": 100},
    )
    aws.budgets.add_response(
        "describe_budgets",
        {"Budgets": [budget("trending", 100, 70, 130), budget("over", 50, 55.555)]},
        {"AccountId": "111111111111", "MaxResults": 100, "NextToken": "t2"},
    )

    result = aws.tools.budgets_status()

    assert [b["status"] for b in result["budgets"]] == ["OVER_BUDGET", "FORECAST_OVER", "OK"]
    assert result["budgets"][0]["actual"] == 55.56
    assert result["budgets"][0]["used_pct"] == 111.1
    assert result["budgets"][1]["forecast_pct"] == 130.0
    assert result["over_budget"] == 1
    assert result["cost_explorer_requests"] == 0
    assert result["summary"] == "3 budgets: 1 over budget, 1 forecast to exceed, 1 on track."


def test_budgets_not_found_means_no_budgets(aws):
    aws.sts.add_response(
        "get_caller_identity",
        {"Account": "111111111111", "Arn": "arn:aws:iam::111111111111:user/x", "UserId": "X"},
    )
    aws.budgets.add_client_error("describe_budgets", "NotFoundException", "no budgets")
    result = aws.tools.budgets_status()
    assert result["count"] == 0
    assert result["summary"] == "No budgets are defined for this account."


# ----------------------------------------------------------------------- errors


def test_access_denied_is_actionable(aws):
    aws.ce.add_client_error(
        "get_cost_and_usage",
        "AccessDeniedException",
        "User is not authorized to perform: ce:GetCostAndUsage",
    )
    expected = r"Access denied for ce:GetCostAndUsage.*iam-policy\.json"
    with pytest.raises(AwsCostError, match=expected):
        aws.tools.cost_by_service()


def test_data_unavailable(aws):
    aws.ce.add_client_error("get_cost_and_usage", "DataUnavailableException", "Data not available")
    with pytest.raises(AwsCostError, match="no data for this request yet"):
        aws.tools.cost_by_service()


def test_forecast_data_unavailable(aws):
    expect_cost(aws, ce_response(), "2026-11-01", "2026-12-09")
    aws.ce.add_client_error("get_cost_forecast", "DataUnavailableException", "Insufficient data")
    with pytest.raises(AwsCostError, match="billing history"):
        aws.tools.forecast_month_end()


def test_budgets_access_denied(aws):
    aws.sts.add_response(
        "get_caller_identity",
        {"Account": "111111111111", "Arn": "arn:aws:iam::111111111111:user/x", "UserId": "X"},
    )
    aws.budgets.add_client_error("describe_budgets", "AccessDeniedException", "denied")
    with pytest.raises(AwsCostError, match="budgets:ViewBudget"):
        aws.tools.budgets_status()


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("LimitExceededException", "throttled"),
        ("ExpiredTokenException", "expired or invalid"),
        ("BillExpirationException", "outside the billing data"),
        ("ValidationException", r"failed \(ValidationException\)"),
    ],
)
def test_other_client_errors(aws, code, message):
    aws.ce.add_client_error("get_anomalies", code, "details")
    with pytest.raises(AwsCostError, match=message):
        aws.tools.cost_anomalies()


def test_errors_are_not_cached(aws):
    aws.ce.add_client_error("get_cost_and_usage", "LimitExceededException", "slow down")
    with pytest.raises(AwsCostError):
        aws.tools.cost_by_service()
    expect_cost(
        aws,
        ce_response(period("2026-12-01", "2026-12-10", {"Amazon EC2": 1.0})),
        "2026-12-01",
        "2026-12-10",
        group_by=BY_SERVICE,
    )
    assert aws.tools.cost_by_service()["total"] == 1.0


def test_invalid_input_makes_no_aws_call(aws):
    with pytest.raises(InputError):
        aws.tools.cost_by_service("not-a-date")
    with pytest.raises(InputError, match="93 days"):
        aws.tools.cost_by_service("2026-01-01", "2026-12-01", granularity="DAILY")
    assert aws.client.billable_requests == 0
