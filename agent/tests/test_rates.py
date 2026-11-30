import json

import pytest

from wonway.fxmath import to_rate_e18
from wonway.rates import (
    HttpJsonRateProvider,
    RandomWalkRateProvider,
    RateError,
    RateFeed,
    RateQuote,
    StaticRateProvider,
    default_providers,
)

NOW = 1_800_000_000.0


class CountingProvider:
    def __init__(self, name, values):
        self.name = name
        self._values = list(values)
        self.calls = 0

    def fetch(self, now):
        self.calls += 1
        value = self._values.pop(0) if len(self._values) > 1 else self._values[0]
        if isinstance(value, Exception):
            raise value
        return RateQuote(to_rate_e18(value), self.name, now)


def test_static_provider():
    provider = StaticRateProvider(1400)
    assert provider.fetch(NOW) == RateQuote(to_rate_e18(1400), "static", NOW)
    provider.set(1410.5)
    assert provider.fetch(NOW).rate_e18 == to_rate_e18(1410.5)


def test_http_provider_parses_json_and_reports_failures():
    ok = HttpJsonRateProvider("x", "https://example.invalid", lambda p: p["rates"]["KRW"],
                              opener=lambda url, timeout: json.dumps({"rates": {"KRW": 1391.5}}).encode())
    assert ok.fetch(NOW).rate_e18 == to_rate_e18(1391.5)

    def boom(url, timeout):
        raise OSError("network down")

    for opener in (boom, lambda u, t: b"not json", lambda u, t: b'{"rates": {}}', lambda u, t: b'{"rates": {"KRW": 0}}'):
        provider = HttpJsonRateProvider("bad", "https://example.invalid", lambda p: p["rates"]["KRW"], opener=opener)
        with pytest.raises(RateError):
            provider.fetch(NOW)


def test_default_provider_extractors_understand_their_payloads():
    frankfurter, er_api = default_providers()
    frankfurter._opener = lambda u, t: json.dumps(
        {"amount": 1.0, "base": "USD", "date": "2026-11-28", "rates": {"KRW": 1389.2}}
    ).encode()
    er_api._opener = lambda u, t: json.dumps(
        {"result": "success", "base_code": "USD", "rates": {"USD": 1, "KRW": 1390.1}}
    ).encode()
    assert frankfurter.fetch(NOW).rate_e18 == to_rate_e18(1389.2)
    assert er_api.fetch(NOW).rate_e18 == to_rate_e18(1390.1)
    assert frankfurter.url.startswith("https://") and er_api.url.startswith("https://")


def test_feed_falls_back_to_the_next_provider():
    first = CountingProvider("first", [RateError("first: down")])
    second = CountingProvider("second", [1400])
    feed = RateFeed([first, second])
    quote = feed.get(NOW)
    assert quote.source == "second"
    assert feed.errors == ["first: down"]


def test_feed_caches_within_the_ttl():
    provider = CountingProvider("p", [1400, 1401])
    feed = RateFeed([provider], cache_ttl_s=60)
    assert feed.get(NOW).rate_e18 == to_rate_e18(1400)
    assert feed.get(NOW + 59).rate_e18 == to_rate_e18(1400)
    assert provider.calls == 1
    assert feed.get(NOW + 60).rate_e18 == to_rate_e18(1401)
    assert provider.calls == 2


def test_feed_rejects_implausible_jumps_and_keeps_the_last_good_quote():
    provider = CountingProvider("p", [1400, 1600, 1405])
    feed = RateFeed([provider], cache_ttl_s=0, max_jump_bps=500)
    assert feed.get(NOW).rate_e18 == to_rate_e18(1400)

    stale = feed.get(NOW + 10)  # 1600 is a 14% jump: rejected
    assert stale.rate_e18 == to_rate_e18(1400)
    assert stale.fetched_at == NOW
    assert "jump" in feed.errors[0]

    assert feed.get(NOW + 20).rate_e18 == to_rate_e18(1405)
    assert feed.last.fetched_at == NOW + 20


def test_feed_raises_when_nothing_was_ever_available():
    feed = RateFeed([CountingProvider("p", [RateError("p: down")])])
    with pytest.raises(RateError, match="no reference rate available"):
        feed.get(NOW)
    with pytest.raises(ValueError):
        RateFeed([])


def test_random_walk_is_deterministic_per_seed():
    a = [RandomWalkRateProvider(1400, seed=3).fetch(NOW).rate_e18 for _ in range(1)]
    b = [RandomWalkRateProvider(1400, seed=3).fetch(NOW).rate_e18 for _ in range(1)]
    assert a == b
    walk = RandomWalkRateProvider(1400, step_bps=5, seed=11)
    rates = [walk.fetch(NOW + i).rate_e18 for i in range(200)]
    assert len(set(rates)) > 100
    assert all(to_rate_e18(1300) < r < to_rate_e18(1500) for r in rates)
