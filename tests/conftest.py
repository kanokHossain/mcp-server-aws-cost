from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

import boto3
import pytest
from botocore.stub import Stubber

from mcp_server_aws_cost.aws import CostClient
from mcp_server_aws_cost.config import Settings
from mcp_server_aws_cost.tools import CostTools

TODAY = date(2026, 12, 9)


@pytest.fixture(autouse=True)
def _isolated_aws_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make sure no test can pick up real credentials or profiles."""
    for var in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_CONFIG_FILE", "/nonexistent/aws-config")
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", "/nonexistent/aws-credentials")


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@dataclass
class StubbedAws:
    tools: CostTools
    client: CostClient
    ce: Stubber
    budgets: Stubber
    sts: Stubber


def make_stubbed(today: date = TODAY, cache_ttl: int = 3600) -> tuple[StubbedAws, list[Stubber]]:
    clients = {
        name: boto3.client(
            name,
            region_name="us-east-1",
            aws_access_key_id="testing",
            aws_secret_access_key="testing",
        )
        for name in ("ce", "budgets", "sts")
    }
    stubbers = {name: Stubber(client) for name, client in clients.items()}
    for stubber in stubbers.values():
        stubber.activate()
    client = CostClient(Settings(cache_ttl_seconds=cache_ttl), client_factory=clients.__getitem__)
    tools = CostTools(client, today=lambda: today)
    aws = StubbedAws(tools, client, stubbers["ce"], stubbers["budgets"], stubbers["sts"])
    return aws, list(stubbers.values())


@pytest.fixture
def aws():
    stubbed, stubbers = make_stubbed()
    yield stubbed
    for stubber in stubbers:
        stubber.assert_no_pending_responses()
        stubber.deactivate()


def period(
    start: str,
    end: str,
    groups: dict[str, float] | None = None,
    total: float | None = None,
    metric: str = "UnblendedCost",
    estimated: bool = False,
) -> dict[str, Any]:
    """Build one Cost Explorer ``ResultsByTime`` entry (``end`` is exclusive, as in AWS)."""
    item: dict[str, Any] = {
        "TimePeriod": {"Start": start, "End": end},
        "Estimated": estimated,
        "Total": {},
        "Groups": [],
    }
    if groups is not None:
        item["Groups"] = [
            {"Keys": [key], "Metrics": {metric: {"Amount": str(amount), "Unit": "USD"}}}
            for key, amount in groups.items()
        ]
    if total is not None:
        item["Total"] = {metric: {"Amount": str(total), "Unit": "USD"}}
    return item


def ce_response(*periods: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"ResultsByTime": list(periods), **extra}
