"""Configuration loaded from environment variables."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

# Cost Explorer metric names accepted by GetCostAndUsage.
METRICS: tuple[str, ...] = (
    "UnblendedCost",
    "AmortizedCost",
    "BlendedCost",
    "NetUnblendedCost",
    "NetAmortizedCost",
)

DEFAULT_REGION = "us-east-1"
DEFAULT_CACHE_TTL_SECONDS = 3600
DEFAULT_METRIC = "UnblendedCost"
DEFAULT_CURRENCY = "USD"


class ConfigError(ValueError):
    """Raised when an environment variable has an invalid value."""


@dataclass(frozen=True)
class Settings:
    """Runtime settings for the server."""

    profile: str | None = None
    region: str = DEFAULT_REGION
    cache_ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS
    metric: str = DEFAULT_METRIC
    currency: str = DEFAULT_CURRENCY

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if env is None else env

        ttl_raw = env.get("AWS_COST_MCP_CACHE_TTL", str(DEFAULT_CACHE_TTL_SECONDS)).strip()
        try:
            ttl = int(ttl_raw)
        except ValueError as exc:
            raise ConfigError(
                f"AWS_COST_MCP_CACHE_TTL must be a whole number of seconds, got {ttl_raw!r}"
            ) from exc
        if ttl < 0:
            raise ConfigError("AWS_COST_MCP_CACHE_TTL must be 0 (disabled) or a positive number")

        metric = normalize_metric(env.get("AWS_COST_MCP_METRIC", DEFAULT_METRIC))

        currency = env.get("AWS_COST_MCP_CURRENCY", DEFAULT_CURRENCY).strip().upper()
        if not currency:
            currency = DEFAULT_CURRENCY

        region = (
            env.get("AWS_REGION", "").strip()
            or env.get("AWS_DEFAULT_REGION", "").strip()
            or DEFAULT_REGION
        )
        profile = env.get("AWS_PROFILE", "").strip() or None

        return cls(
            profile=profile,
            region=region,
            cache_ttl_seconds=ttl,
            metric=metric,
            currency=currency,
        )


def normalize_metric(value: str) -> str:
    """Return the canonical Cost Explorer metric name, case-insensitively."""
    cleaned = value.strip().replace("_", "").replace("-", "").lower()
    for metric in METRICS:
        if metric.lower() == cleaned:
            return metric
    raise ConfigError(f"Unknown cost metric {value!r}. Use one of: {', '.join(METRICS)}")
