import os
import sys

import pytest
from mcp import Client, StdioServerParameters

from conftest import ce_response, make_stubbed, period
from mcp_server_aws_cost.server import build_server, main

EXPECTED_TOOLS = {
    "get_cost_by_service",
    "get_cost_by_account",
    "get_cost_by_tag",
    "compare_month_to_date",
    "get_cost_forecast",
    "get_top_cost_changes",
    "get_cost_anomalies",
    "get_budgets_status",
}

pytestmark = pytest.mark.anyio


@pytest.fixture
def stubbed():
    aws, stubbers = make_stubbed()
    yield aws
    for stubber in stubbers:
        stubber.deactivate()


async def test_lists_all_tools_as_read_only():
    async with Client(build_server()) as client:
        result = await client.list_tools()
    assert {tool.name for tool in result.tools} == EXPECTED_TOOLS
    for tool in result.tools:
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False
        assert tool.description


async def test_call_tool_returns_structured_result(stubbed):
    stubbed.ce.add_response(
        "get_cost_and_usage",
        ce_response(period("2026-12-01", "2026-12-10", {"Amazon EC2": 12.345})),
    )
    async with Client(build_server(lambda: stubbed.tools)) as client:
        result = await client.call_tool("get_cost_by_service", {})
    assert result.is_error is False
    assert result.structured_content["total"] == 12.35
    assert result.structured_content["services"][0]["name"] == "Amazon EC2"
    assert '"total": 12.35' in result.content[0].text


async def test_aws_errors_become_tool_errors(stubbed):
    stubbed.ce.add_client_error("get_cost_and_usage", "AccessDeniedException", "not authorized")
    async with Client(build_server(lambda: stubbed.tools)) as client:
        result = await client.call_tool("get_cost_by_service", {})
    assert result.is_error is True
    assert "Access denied" in result.content[0].text


async def test_invalid_arguments_are_rejected(stubbed):
    async with Client(build_server(lambda: stubbed.tools)) as client:
        bad_enum = await client.call_tool("get_cost_by_service", {"granularity": "HOURLY"})
        bad_date = await client.call_tool("get_cost_by_service", {"start_date": "12/01/2026"})
    assert bad_enum.is_error is True
    assert bad_date.is_error is True
    assert "YYYY-MM-DD" in bad_date.content[0].text
    assert stubbed.client.billable_requests == 0


async def test_server_starts_over_stdio_without_credentials(tmp_path):
    env = {
        "PATH": os.environ.get("PATH", ""),
        "AWS_CONFIG_FILE": str(tmp_path / "missing-config"),
        "AWS_SHARED_CREDENTIALS_FILE": str(tmp_path / "missing-credentials"),
    }
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "mcp_server_aws_cost"], env=env
    )
    async with Client(params) as client:
        result = await client.list_tools()
    assert {tool.name for tool in result.tools} == EXPECTED_TOOLS


def test_main_rejects_invalid_configuration(monkeypatch):
    monkeypatch.setenv("AWS_COST_MCP_METRIC", "Bogus")
    with pytest.raises(SystemExit, match="Unknown cost metric"):
        main()
