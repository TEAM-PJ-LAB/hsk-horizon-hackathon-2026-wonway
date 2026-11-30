"""Interfaces between the agent and the outside world.

The agent only talks to these protocols. `sim.py` implements them in memory and
`onchain.py` implements them against the deployed contracts, so the same agent code
runs in tests, in the offline demo and on HSK Chain.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from .risk import RiskLimits


@dataclass(frozen=True)
class TokenSpec:
    usd_decimals: int = 6
    krw_decimals: int = 18

    @property
    def usd_unit(self) -> int:
        return 10**self.usd_decimals

    @property
    def krw_unit(self) -> int:
        return 10**self.krw_decimals


@dataclass(frozen=True)
class PoolState:
    reserve_usd: int
    reserve_krw: int
    fee_bps: int = 30


@dataclass(frozen=True)
class Balances:
    usd: int
    krw: int


class DeskError(RuntimeError):
    """The desk (contract or simulator) rejected an action."""


class VenueError(RuntimeError):
    """The trading venue rejected a swap (for example: output below minOut)."""


class Venue(Protocol):
    def state(self) -> PoolState: ...

    def quote(self, usd_to_krw: bool, amount_in: int) -> int: ...


class Registry(Protocol):
    def status(self, invoice_id: str) -> str: ...

    def remaining_usd(self, invoice_id: str) -> int: ...


class Desk(Protocol):
    tokens: TokenSpec

    def limits(self) -> RiskLimits: ...

    def balances(self) -> Balances: ...

    def ref_rate(self) -> tuple[int, float]:
        """(rate_e18, updated_at)"""
        ...

    def paused(self) -> bool: ...

    def remaining_daily_usd(self, now: float) -> int: ...

    def update_rate(self, rate_e18: int, now: float) -> None: ...

    def swap(self, usd_to_krw: bool, amount_in: int, min_out: int, now: float) -> int: ...

    def fill_invoice(self, invoice_id: str, usd_in: int, min_krw_out: int, now: float) -> int: ...

    def fill_invoice_internal(self, invoice_id: str, usd_in: int, krw_out: int, now: float) -> int: ...
