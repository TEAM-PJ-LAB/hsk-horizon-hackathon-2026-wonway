"""Risk limits for the FX desk.

`RiskEngine` reproduces the checks FxDesk.sol enforces on-chain (rate freshness, per-trade
cap, daily cap, drawdown breaker). The agent runs it before sending a transaction so it
never submits a trade the contract would reject, and the simulator uses the same class as
its stand-in for the contract.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from .fxmath import BPS

DAY_SECONDS = 86_400


@dataclass(frozen=True)
class RiskLimits:
    per_trade_cap_usd: int  # USD token units
    daily_cap_usd: int  # USD token units
    max_deviation_bps: int = 100  # execution shortfall vs reference rate
    max_drawdown_bps: int = 200  # NAV drop from peak that halts trading
    max_rate_age_s: int = 900  # reference rate older than this is stale

    def validate(self) -> None:
        if self.per_trade_cap_usd <= 0:
            raise ValueError("per_trade_cap_usd must be positive")
        if self.daily_cap_usd < self.per_trade_cap_usd:
            raise ValueError("daily_cap_usd must be >= per_trade_cap_usd")
        if not 0 <= self.max_deviation_bps <= 1_000:
            raise ValueError("max_deviation_bps must be within 0..1000")
        if not 0 < self.max_drawdown_bps <= 5_000:
            raise ValueError("max_drawdown_bps must be within 1..5000")
        if not 0 < self.max_rate_age_s <= DAY_SECONDS:
            raise ValueError("max_rate_age_s must be within 1..86400")


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str = ""

    def __bool__(self) -> bool:
        return self.allowed


OK = Decision(True)


class RiskEngine:
    def __init__(self, limits: RiskLimits, peak_nav_usd: int = 0) -> None:
        limits.validate()
        self.limits = limits
        self.peak_nav_usd = peak_nav_usd
        self.volume_day = -1
        self.volume_usd_today = 0
        self.halted = False
        self.halt_reason = ""

    # ------------------------------------------------------------ configuration

    def update_limits(self, **changes: int) -> RiskLimits:
        new_limits = replace(self.limits, **changes)
        new_limits.validate()
        self.limits = new_limits
        return new_limits

    def halt(self, reason: str) -> None:
        self.halted = True
        self.halt_reason = reason

    def resume(self, nav_usd: int | None = None) -> None:
        self.halted = False
        self.halt_reason = ""
        if nav_usd is not None:
            self.peak_nav_usd = nav_usd

    # ------------------------------------------------------------ volume

    def _roll_day(self, now: float) -> None:
        day = int(now // DAY_SECONDS)
        if day != self.volume_day:
            self.volume_day = day
            self.volume_usd_today = 0

    def remaining_daily_usd(self, now: float) -> int:
        if int(now // DAY_SECONDS) != self.volume_day:
            return self.limits.daily_cap_usd
        return max(self.limits.daily_cap_usd - self.volume_usd_today, 0)

    # ------------------------------------------------------------ checks

    def check_trade(self, now: float, trade_usd: int, rate_age_s: float) -> Decision:
        """Would FxDesk accept a trade worth `trade_usd` right now?"""
        if self.halted:
            return Decision(False, f"halted: {self.halt_reason}")
        if rate_age_s > self.limits.max_rate_age_s:
            return Decision(False, f"stale reference rate ({rate_age_s:.0f}s old)")
        if trade_usd <= 0:
            return Decision(False, "zero-size trade")
        if trade_usd > self.limits.per_trade_cap_usd:
            return Decision(False, "per-trade cap exceeded")
        if trade_usd > self.remaining_daily_usd(now):
            return Decision(False, "daily cap exceeded")
        return OK

    def record_trade(self, now: float, trade_usd: int) -> None:
        self._roll_day(now)
        self.volume_usd_today += trade_usd

    # ------------------------------------------------------------ NAV

    def add_capital(self, usd_value: int) -> None:
        self.peak_nav_usd += usd_value

    def remove_capital(self, usd_value: int) -> None:
        """Deposits, withdrawals and invoice payouts move the baseline; they are not losses."""
        self.peak_nav_usd = max(self.peak_nav_usd - usd_value, 0)

    def mark_nav(self, nav_usd: int) -> bool:
        """Update the peak; returns True when the drawdown breaker trips."""
        if nav_usd >= self.peak_nav_usd:
            self.peak_nav_usd = nav_usd
            return False
        if nav_usd * BPS < self.peak_nav_usd * (BPS - self.limits.max_drawdown_bps):
            self.halt("drawdown breaker")
            return True
        return False
