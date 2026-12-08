"""Thin, read-only wrapper around the boto3 Cost Explorer, Budgets and STS clients.

Responsibilities:

- create boto3 clients lazily, so the server can start and list its tools
  without credentials;
- follow pagination;
- cache responses in memory to avoid repeated paid Cost Explorer requests;
- count billable Cost Explorer requests;
- translate AWS errors into short, actionable messages.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    EndpointConnectionError,
    NoCredentialsError,
    NoRegionError,
    PartialCredentialsError,
    ProfileNotFound,
)

from .cache import TTLCache
from .config import Settings

FORECAST_METRICS = {
    "UnblendedCost": "UNBLENDED_COST",
    "AmortizedCost": "AMORTIZED_COST",
    "BlendedCost": "BLENDED_COST",
    "NetUnblendedCost": "NET_UNBLENDED_COST",
    "NetAmortizedCost": "NET_AMORTIZED_COST",
}

_ACCESS_DENIED = {"AccessDeniedException", "AccessDenied", "UnauthorizedOperation"}
_THROTTLED = {"LimitExceededException", "ThrottlingException", "TooManyRequestsException"}
_BAD_CREDENTIALS = {
    "ExpiredToken",
    "ExpiredTokenException",
    "InvalidClientTokenId",
    "UnrecognizedClientException",
}
_CREDENTIAL_ERRORS = (NoCredentialsError, PartialCredentialsError, ProfileNotFound)

# Safety cap on pages per logical query (each page is a billable request).
MAX_PAGES = 20


class AwsCostError(Exception):
    """An anticipated AWS failure with a message that is safe to show the user."""


class CostClient:
    def __init__(
        self,
        settings: Settings,
        cache: TTLCache | None = None,
        client_factory: Callable[[str], Any] | None = None,
    ) -> None:
        self.settings = settings
        self.cache = cache if cache is not None else TTLCache(settings.cache_ttl_seconds)
        self._client_factory = client_factory or self._default_client_factory
        self._clients: dict[str, Any] = {}
        self._lock = threading.Lock()
        self._session: boto3.session.Session | None = None
        self.billable_requests = 0

    # ------------------------------------------------------------------ clients

    def _default_client_factory(self, service: str) -> Any:
        if self._session is None:
            self._session = boto3.session.Session(profile_name=self.settings.profile)
        return self._session.client(
            service,
            region_name=self.settings.region,
            config=Config(retries={"mode": "standard", "max_attempts": 3}),
        )

    def _client(self, service: str) -> Any:
        with self._lock:
            if service not in self._clients:
                with translate_errors(service):
                    self._clients[service] = self._client_factory(service)
            return self._clients[service]

    # ------------------------------------------------------------------ caching

    def _cached(self, namespace: str, params: dict[str, Any], fetch: Callable[[], Any]) -> Any:
        key = TTLCache.make_key(namespace, params)
        found, value = self.cache.get(key)
        if found:
            return value
        value = fetch()
        self.cache.set(key, value)
        return value

    # ------------------------------------------------------------ cost explorer

    def get_cost_and_usage(
        self,
        time_period: dict[str, str],
        granularity: str,
        metric: str,
        group_by: list[dict[str, str]] | None = None,
        filter_expression: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Return ``{"ResultsByTime": [...], "DimensionValueAttributes": [...]}``."""
        params: dict[str, Any] = {
            "TimePeriod": time_period,
            "Granularity": granularity,
            "Metrics": [metric],
        }
        if group_by:
            params["GroupBy"] = group_by
        if filter_expression:
            params["Filter"] = filter_expression

        def fetch() -> dict[str, Any]:
            ce = self._client("ce")
            results: list[dict[str, Any]] = []
            attributes: list[dict[str, Any]] = []
            token: str | None = None
            for _ in range(MAX_PAGES):
                request = dict(params)
                if token:
                    request["NextPageToken"] = token
                with translate_errors("ce:GetCostAndUsage"):
                    self.billable_requests += 1
                    response = ce.get_cost_and_usage(**request)
                results.extend(response.get("ResultsByTime", []))
                attributes.extend(response.get("DimensionValueAttributes", []))
                token = response.get("NextPageToken")
                if not token:
                    break
            return {"ResultsByTime": results, "DimensionValueAttributes": attributes}

        return self._cached("ce.get_cost_and_usage", params, fetch)

    def get_cost_forecast(
        self,
        time_period: dict[str, str],
        metric: str,
        granularity: str = "MONTHLY",
        prediction_interval_level: int = 80,
    ) -> dict[str, Any]:
        params = {
            "TimePeriod": time_period,
            "Metric": FORECAST_METRICS[metric],
            "Granularity": granularity,
            "PredictionIntervalLevel": prediction_interval_level,
        }

        def fetch() -> dict[str, Any]:
            ce = self._client("ce")
            with translate_errors("ce:GetCostForecast"):
                self.billable_requests += 1
                response = ce.get_cost_forecast(**params)
            return {
                "Total": response.get("Total", {}),
                "ForecastResultsByTime": response.get("ForecastResultsByTime", []),
            }

        return self._cached("ce.get_cost_forecast", params, fetch)

    def get_anomalies(
        self,
        start: str,
        end: str,
        min_total_impact: float,
        max_results: int,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "DateInterval": {"StartDate": start, "EndDate": end},
            "MaxResults": max_results,
        }
        if min_total_impact > 0:
            params["TotalImpact"] = {
                "NumericOperator": "GREATER_THAN_OR_EQUAL",
                "StartValue": float(min_total_impact),
            }

        def fetch() -> list[dict[str, Any]]:
            ce = self._client("ce")
            anomalies: list[dict[str, Any]] = []
            token: str | None = None
            for _ in range(MAX_PAGES):
                request = dict(params)
                if token:
                    request["NextPageToken"] = token
                with translate_errors("ce:GetAnomalies"):
                    self.billable_requests += 1
                    response = ce.get_anomalies(**request)
                anomalies.extend(response.get("Anomalies", []))
                token = response.get("NextPageToken")
                if not token or len(anomalies) >= max_results:
                    break
            return anomalies[:max_results]

        return self._cached("ce.get_anomalies", params, fetch)

    # ------------------------------------------------------------------ budgets

    def get_account_id(self) -> str:
        def fetch() -> str:
            sts = self._client("sts")
            with translate_errors("sts:GetCallerIdentity"):
                return sts.get_caller_identity()["Account"]

        return self._cached("sts.account_id", {}, fetch)

    def describe_budgets(self, account_id: str) -> list[dict[str, Any]]:
        def fetch() -> list[dict[str, Any]]:
            client = self._client("budgets")
            budgets: list[dict[str, Any]] = []
            token: str | None = None
            for _ in range(MAX_PAGES):
                request: dict[str, Any] = {"AccountId": account_id, "MaxResults": 100}
                if token:
                    request["NextToken"] = token
                try:
                    with translate_errors("budgets:ViewBudget"):
                        response = client.describe_budgets(**request)
                except _NotFound:
                    return []
                budgets.extend(response.get("Budgets", []))
                token = response.get("NextToken")
                if not token:
                    break
            return budgets

        return self._cached("budgets.describe_budgets", {"AccountId": account_id}, fetch)


class _NotFound(AwsCostError):
    """Budgets returns NotFoundException when an account has no budgets."""


@contextmanager
def translate_errors(operation: str) -> Iterator[None]:
    """Convert boto errors into :class:`AwsCostError` with actionable messages."""
    try:
        yield
    except ClientError as exc:
        error = exc.response.get("Error", {})
        code = error.get("Code", "")
        message = error.get("Message", "") or str(exc)
        if code in _ACCESS_DENIED:
            raise AwsCostError(
                f"Access denied for {operation}. Grant the read-only actions in iam-policy.json "
                f"to the AWS identity this server uses. AWS said: {message}"
            ) from exc
        if code == "DataUnavailableException":
            raise AwsCostError(
                "Cost Explorer has no data for this request yet. If Cost Explorer was enabled "
                "recently, data can take up to 24 hours to appear; forecasts also need enough "
                f"billing history. AWS said: {message}"
            ) from exc
        if code == "BillExpirationException":
            raise AwsCostError(
                "The requested period is outside the billing data Cost Explorer keeps. "
                f"AWS said: {message}"
            ) from exc
        if code in _THROTTLED:
            raise AwsCostError(
                f"AWS throttled {operation}. Wait a moment and try again. AWS said: {message}"
            ) from exc
        if code == "NotFoundException":
            raise _NotFound(message) from exc
        if code in _BAD_CREDENTIALS:
            raise AwsCostError(
                "AWS rejected the credentials (expired or invalid). Refresh them, for example "
                f"with `aws sso login`, and try again. AWS said: {message}"
            ) from exc
        raise AwsCostError(f"{operation} failed ({code or 'error'}): {message}") from exc
    except _CREDENTIAL_ERRORS as exc:
        raise AwsCostError(
            "No usable AWS credentials were found. Set AWS_PROFILE to a configured profile "
            "(or provide credentials through the standard AWS environment variables). "
            f"Details: {exc}"
        ) from exc
    except NoRegionError as exc:
        raise AwsCostError(
            "No AWS region configured. Set AWS_REGION (for example us-east-1)."
        ) from exc
    except EndpointConnectionError as exc:
        raise AwsCostError(f"Could not reach the AWS endpoint for {operation}: {exc}") from exc
    except BotoCoreError as exc:
        raise AwsCostError(f"{operation} failed: {exc}") from exc
