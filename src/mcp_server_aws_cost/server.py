"""MCP server definition: registers the read-only cost tools."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from . import __version__
from .aws import AwsCostError, CostClient
from .config import ConfigError, Settings
from .dates import InputError
from .tools import CostTools

logger = logging.getLogger(__name__)

INSTRUCTIONS = """\
Read-only access to AWS Cost Explorer and AWS Budgets for the configured AWS account.
Dates are inclusive, in YYYY-MM-DD (UTC). When the user gives no dates, omit them:
the tools default to sensible periods (month to date, last full month, last 30 days).
Each Cost Explorer request is billed by AWS, so prefer one well-scoped call over many,
and reuse earlier results in the conversation. Results are cached in memory for a while.
"""

READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)

StartDate = Annotated[
    str | None,
    Field(description="First day to include, YYYY-MM-DD. Defaults depend on the tool."),
]
EndDate = Annotated[
    str | None,
    Field(description="Last day to include (inclusive), YYYY-MM-DD. Future dates are clamped."),
]
Granularity = Annotated[
    Literal["DAILY", "MONTHLY"],
    Field(description="MONTHLY (default) or DAILY. DAILY is limited to 93 days."),
]
Metric = Annotated[
    Literal["UnblendedCost", "AmortizedCost", "BlendedCost", "NetUnblendedCost", "NetAmortizedCost"]
    | None,
    Field(description="Cost metric. Defaults to the server setting (normally UnblendedCost)."),
]
TopN = Annotated[int, Field(ge=1, le=50, description="How many rows to list before 'Other'.")]

ToolsProvider = Callable[[], CostTools]


def _default_provider() -> ToolsProvider:
    """Create the AWS client lazily, on the first tool call, and reuse it."""
    lock = threading.Lock()
    holder: dict[str, CostTools] = {}

    def provide() -> CostTools:
        with lock:
            if "tools" not in holder:
                holder["tools"] = CostTools(CostClient(Settings.from_env()))
            return holder["tools"]

    return provide


def _call(provider: ToolsProvider, fn: Callable[[CostTools], dict[str, Any]]) -> dict[str, Any]:
    try:
        return fn(provider())
    except (AwsCostError, InputError, ConfigError) as exc:
        raise ToolError(str(exc)) from exc


def build_server(provider: ToolsProvider | None = None) -> MCPServer:
    """Build the MCP server. ``provider`` lets tests inject stubbed AWS clients."""
    tools = provider or _default_provider()
    server = MCPServer(
        "aws-cost",
        instructions=INSTRUCTIONS,
        version=__version__,
    )

    @server.tool(title="Cost by service", annotations=READ_ONLY)
    def get_cost_by_service(
        start_date: StartDate = None,
        end_date: EndDate = None,
        granularity: Granularity = "MONTHLY",
        metric: Metric = None,
        top_n: TopN = 10,
    ) -> dict[str, Any]:
        """AWS cost broken down by service for a date range (default: month to date)."""
        return _call(
            tools, lambda t: t.cost_by_service(start_date, end_date, granularity, metric, top_n)
        )

    @server.tool(title="Cost by linked account", annotations=READ_ONLY)
    def get_cost_by_account(
        start_date: StartDate = None,
        end_date: EndDate = None,
        granularity: Granularity = "MONTHLY",
        metric: Metric = None,
        top_n: TopN = 10,
    ) -> dict[str, Any]:
        """AWS cost broken down by linked (member) account, with account names when available.

        Useful in an AWS Organizations management account. Default range: month to date.
        """
        return _call(
            tools, lambda t: t.cost_by_account(start_date, end_date, granularity, metric, top_n)
        )

    @server.tool(title="Cost by tag", annotations=READ_ONLY)
    def get_cost_by_tag(
        tag_key: Annotated[
            str,
            Field(description="An activated cost allocation tag key, for example 'Environment'."),
        ],
        start_date: StartDate = None,
        end_date: EndDate = None,
        granularity: Granularity = "MONTHLY",
        metric: Metric = None,
        top_n: TopN = 10,
    ) -> dict[str, Any]:
        """AWS cost broken down by the values of one cost allocation tag (default: month to date).

        Untagged spend is reported as '(untagged)'. The tag must be activated as a cost
        allocation tag in the Billing console.
        """
        return _call(
            tools,
            lambda t: t.cost_by_tag(tag_key, start_date, end_date, granularity, metric, top_n),
        )

    @server.tool(title="Month to date vs last month", annotations=READ_ONLY)
    def compare_month_to_date(
        metric: Metric = None,
        top_n: Annotated[int, Field(ge=1, le=20, description="Services listed per direction.")] = 5,
    ) -> dict[str, Any]:
        """Compare this month's spend so far with the same days of last month.

        Also returns last month's full total and the services that moved the most.
        """
        return _call(tools, lambda t: t.compare_month_to_date(metric, top_n))

    @server.tool(title="Month-end forecast", annotations=READ_ONLY)
    def get_cost_forecast(
        metric: Metric = None,
        prediction_interval_level: Annotated[
            int, Field(ge=51, le=99, description="Confidence level of the forecast range, in %.")
        ] = 80,
    ) -> dict[str, Any]:
        """Forecast this month's total: actual spend so far plus the AWS forecast to month end."""
        return _call(tools, lambda t: t.forecast_month_end(metric, prediction_interval_level))

    @server.tool(title="Top cost changes", annotations=READ_ONLY)
    def get_top_cost_changes(
        base_start: Annotated[str | None, Field(description="Start of the earlier period.")] = None,
        base_end: Annotated[str | None, Field(description="End of the earlier period.")] = None,
        compare_start: Annotated[
            str | None, Field(description="Start of the later period.")
        ] = None,
        compare_end: Annotated[str | None, Field(description="End of the later period.")] = None,
        group_by: Annotated[
            Literal["SERVICE", "LINKED_ACCOUNT", "REGION", "USAGE_TYPE", "INSTANCE_TYPE"],
            Field(description="Dimension to compare by."),
        ] = "SERVICE",
        metric: Metric = None,
        top_n: TopN = 10,
    ) -> dict[str, Any]:
        """Biggest cost increases, decreases and top drivers between two periods.

        Defaults: last full month compared with the month before. If only the later
        period is given, the earlier one is the same number of days just before it.
        """
        return _call(
            tools,
            lambda t: t.top_cost_changes(
                base_start, base_end, compare_start, compare_end, group_by, metric, top_n
            ),
        )

    @server.tool(title="Cost anomalies", annotations=READ_ONLY)
    def get_cost_anomalies(
        start_date: StartDate = None,
        end_date: EndDate = None,
        min_impact: Annotated[
            float, Field(ge=0, description="Only anomalies with at least this total impact.")
        ] = 0.0,
        max_results: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict[str, Any]:
        """Cost anomalies found by AWS Cost Anomaly Detection (default: last 30 days).

        Returns impact, root causes (service, account, region, usage type) and feedback.
        Requires at least one anomaly monitor in the account.
        """
        return _call(
            tools, lambda t: t.cost_anomalies(start_date, end_date, min_impact, max_results)
        )

    @server.tool(title="Budgets status", annotations=READ_ONLY)
    def get_budgets_status() -> dict[str, Any]:
        """Status of every AWS Budget in the account: limit, actual, forecast and whether it is
        over budget, forecast to exceed, or on track."""
        return _call(tools, lambda t: t.budgets_status())

    return server


def main() -> None:
    """Console entry point: serve over stdio."""
    logging.basicConfig(level=logging.WARNING)
    try:
        Settings.from_env()  # fail fast on invalid configuration
    except ConfigError as exc:
        raise SystemExit(f"mcp-server-aws-cost: {exc}") from exc
    build_server().run("stdio")
