import pytest

from mcp_server_aws_cost.cache import TTLCache
from mcp_server_aws_cost.config import ConfigError, Settings, normalize_metric


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_cache_hit_then_expiry():
    clock = FakeClock()
    cache = TTLCache(60, clock=clock)
    cache.set("k", {"v": 1})
    assert cache.get("k") == (True, {"v": 1})
    clock.now += 59
    assert cache.get("k")[0] is True
    clock.now += 1
    assert cache.get("k") == (False, None)
    assert cache.hits == 2
    assert cache.misses == 1


def test_cache_disabled_with_zero_ttl():
    cache = TTLCache(0)
    cache.set("k", 1)
    assert cache.get("k") == (False, None)
    assert len(cache) == 0


def test_cache_evicts_oldest_entries():
    cache = TTLCache(60, max_entries=2)
    for key in ("a", "b", "c"):
        cache.set(key, key)
    assert cache.get("a")[0] is False
    assert cache.get("c") == (True, "c")


def test_cache_key_ignores_dict_order():
    assert TTLCache.make_key("op", {"a": 1, "b": 2}) == TTLCache.make_key("op", {"b": 2, "a": 1})


def test_settings_defaults():
    settings = Settings.from_env({})
    assert settings == Settings(
        profile=None,
        region="us-east-1",
        cache_ttl_seconds=3600,
        metric="UnblendedCost",
        currency="USD",
    )


def test_settings_from_env():
    settings = Settings.from_env(
        {
            "AWS_PROFILE": "billing",
            "AWS_REGION": "eu-central-1",
            "AWS_COST_MCP_CACHE_TTL": "0",
            "AWS_COST_MCP_METRIC": "amortized_cost",
            "AWS_COST_MCP_CURRENCY": "eur",
        }
    )
    assert settings.profile == "billing"
    assert settings.region == "eu-central-1"
    assert settings.cache_ttl_seconds == 0
    assert settings.metric == "AmortizedCost"
    assert settings.currency == "EUR"


def test_settings_falls_back_to_default_region_variable():
    assert Settings.from_env({"AWS_DEFAULT_REGION": "us-west-2"}).region == "us-west-2"


@pytest.mark.parametrize("ttl", ["ten", "-5", "1.5"])
def test_invalid_ttl(ttl):
    with pytest.raises(ConfigError, match="AWS_COST_MCP_CACHE_TTL"):
        Settings.from_env({"AWS_COST_MCP_CACHE_TTL": ttl})


def test_invalid_metric():
    with pytest.raises(ConfigError, match="Unknown cost metric"):
        normalize_metric("ListCost")


@pytest.mark.parametrize("value", ["UnblendedCost", "unblendedcost", "UNBLENDED_COST"])
def test_metric_is_case_insensitive(value):
    assert normalize_metric(value) == "UnblendedCost"
