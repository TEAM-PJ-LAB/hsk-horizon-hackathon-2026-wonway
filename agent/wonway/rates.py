"""KRW/USD reference-rate feed with provider fallback, caching and a sanity band."""

from __future__ import annotations

import json
import random
import urllib.request
from dataclasses import dataclass
from typing import Callable, Protocol

from .fxmath import BPS, to_rate_e18


@dataclass(frozen=True)
class RateQuote:
    rate_e18: int  # KRW per 1 USD, 1e18 fixed point
    source: str
    fetched_at: float

    def age(self, now: float) -> float:
        return max(now - self.fetched_at, 0.0)


class RateError(RuntimeError):
    pass


class RateProvider(Protocol):
    name: str

    def fetch(self, now: float) -> RateQuote: ...


class StaticRateProvider:
    """Fixed rate, for tests and deterministic demos."""

    def __init__(self, krw_per_usd: float, name: str = "static") -> None:
        self.name = name
        self.rate_e18 = to_rate_e18(krw_per_usd)

    def set(self, krw_per_usd: float) -> None:
        self.rate_e18 = to_rate_e18(krw_per_usd)

    def fetch(self, now: float) -> RateQuote:
        return RateQuote(self.rate_e18, self.name, now)


class RandomWalkRateProvider:
    """Seeded random walk around a starting rate, for the local simulator."""

    def __init__(self, start: float, step_bps: float = 5.0, seed: int = 7, name: str = "sim-walk") -> None:
        self.name = name
        self._rate = start
        self._step_bps = step_bps
        self._rng = random.Random(seed)

    def fetch(self, now: float) -> RateQuote:
        self._rate *= 1 + self._rng.gauss(0, self._step_bps) / BPS
        return RateQuote(to_rate_e18(round(self._rate, 6)), self.name, now)


class HttpJsonRateProvider:
    """Reads a JSON endpoint and extracts KRW per USD with `extract`."""

    def __init__(
        self,
        name: str,
        url: str,
        extract: Callable[[dict], float],
        timeout_s: float = 5.0,
        opener: Callable[[str, float], bytes] | None = None,
    ) -> None:
        self.name = name
        self.url = url
        self._extract = extract
        self._timeout_s = timeout_s
        self._opener = opener or _http_get

    def fetch(self, now: float) -> RateQuote:
        try:
            payload = json.loads(self._opener(self.url, self._timeout_s))
            value = float(self._extract(payload))
        except Exception as exc:  # network, JSON and schema problems all mean "try the next source"
            raise RateError(f"{self.name}: {exc}") from exc
        if not value > 0:
            raise RateError(f"{self.name}: non-positive rate {value!r}")
        return RateQuote(to_rate_e18(value), self.name, now)


def _http_get(url: str, timeout_s: float) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "wonway-agent/0.1"})
    with urllib.request.urlopen(request, timeout=timeout_s) as response:  # noqa: S310 (fixed https URLs)
        return response.read()


def default_providers() -> list[RateProvider]:
    """Free, key-less sources. Both publish daily reference rates, not tick data."""
    return [
        HttpJsonRateProvider(
            "frankfurter",
            "https://api.frankfurter.app/latest?from=USD&to=KRW",
            lambda p: p["rates"]["KRW"],
        ),
        HttpJsonRateProvider(
            "open-er-api",
            "https://open.er-api.com/v6/latest/USD",
            lambda p: p["rates"]["KRW"],
        ),
    ]


class RateFeed:
    """Tries providers in order, caches the result and rejects implausible jumps.

    A quote that differs from the last accepted one by more than `max_jump_bps` is treated
    as a bad tick: the next provider is tried and, if none agrees, the last good quote is kept.
    """

    def __init__(
        self,
        providers: list[RateProvider],
        cache_ttl_s: float = 60.0,
        max_jump_bps: int = 500,
    ) -> None:
        if not providers:
            raise ValueError("at least one rate provider is required")
        self._providers = providers
        self._cache_ttl_s = cache_ttl_s
        self._max_jump_bps = max_jump_bps
        self._last: RateQuote | None = None
        self.errors: list[str] = []

    @property
    def last(self) -> RateQuote | None:
        return self._last

    def get(self, now: float) -> RateQuote:
        if self._last is not None and self._last.age(now) < self._cache_ttl_s:
            return self._last

        self.errors = []
        for provider in self._providers:
            try:
                quote = provider.fetch(now)
            except RateError as exc:
                self.errors.append(str(exc))
                continue
            if self._last is not None and not self._plausible(quote.rate_e18, self._last.rate_e18):
                self.errors.append(f"{provider.name}: jump beyond {self._max_jump_bps} bps rejected")
                continue
            self._last = quote
            return quote

        if self._last is not None:
            return self._last  # keep trading on the last good quote until it goes stale
        raise RateError("no reference rate available: " + "; ".join(self.errors))

    def _plausible(self, new: int, old: int) -> bool:
        return abs(new - old) * BPS <= old * self._max_jump_bps
