"""WonWay FX agent.

Two jobs, one loop:

1. Keep the tKRW/USD pool in line with the real KRW/USD rate. When the pool drifts away
   from the reference rate by more than fees, the agent trades the gap (spread capture),
   sized to what is optimal and what the risk limits allow.
2. Convert the USD side of a paid invoice into KRW for the seller, sliced so that each
   slice stays inside the on-chain deviation guard.

Every decision, including every refusal, is written to the journal with its reason.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from . import fxmath
from .fxmath import BPS
from .journal import Journal
from .ports import Desk, DeskError, Registry, Venue, VenueError
from .rates import RateError, RateFeed


@dataclass
class AgentConfig:
    min_edge_bps: float = 5.0  # minimum expected profit, in bps of the trade value
    slippage_bps: int = 10  # tolerance below the quoted output for minOut
    arb_fraction: float = 1.0  # share of the optimal arbitrage size to trade
    max_pool_share_bps: int = 200  # a trade never takes more than this share of a reserve
    min_trade_usd: int = 10 * 10**6  # ignore gaps worth less than this (USD token units)
    min_usd_reserve: int = 0  # inventory the arbitrage leg must leave untouched
    min_krw_reserve: int = 0
    guard_buffer_bps: int = 10  # safety margin kept inside the deviation guard
    rate_push_bps: float = 1.0  # push the rate on-chain when it moved at least this much
    rate_refresh_s: float = 300.0  # ... or when the on-chain rate is this old


@dataclass
class ConversionReport:
    invoice_id: str
    usd_requested: int
    usd_filled: int = 0
    krw_delivered: int = 0
    slices: list[dict[str, Any]] = field(default_factory=list)
    complete: bool = False
    stopped_reason: str = ""


class FxAgent:
    def __init__(
        self,
        feed: RateFeed,
        venue: Venue,
        desk: Desk,
        registry: Registry,
        journal: Journal | None = None,
        config: AgentConfig | None = None,
    ) -> None:
        self.feed = feed
        self.venue = venue
        self.desk = desk
        self.registry = registry
        self.journal = journal or Journal()
        self.config = config or AgentConfig()
        self.realized_profit_usd = 0
        self.trade_count = 0
        self.refusal_count = 0

    # ------------------------------------------------------------------ reference rate

    def sync_rate(self, now: float) -> int:
        """Fetch the reference rate and push it on-chain when it moved or aged."""
        rate, updated_at = self.desk.ref_rate()
        try:
            quote = self.feed.get(now)
        except RateError as exc:
            self.journal.record(now, "rate_error", reason=str(exc))
            return rate

        moved = abs(quote.rate_e18 - rate) * BPS >= rate * self.config.rate_push_bps
        aged = now - updated_at >= self.config.rate_refresh_s
        if moved or aged:
            try:
                self.desk.update_rate(quote.rate_e18, now)
                self.journal.record(now, "rate", rate=fxmath.from_rate_e18(quote.rate_e18), source=quote.source)
            except DeskError as exc:
                self.journal.record(now, "rate_rejected", reason=str(exc), source=quote.source)
        return self.desk.ref_rate()[0]

    # ------------------------------------------------------------------ views

    def nav_usd(self) -> int:
        tokens = self.desk.tokens
        balances = self.desk.balances()
        rate, _ = self.desk.ref_rate()
        return balances.usd + fxmath.krw_to_usd_at_ref(balances.krw, rate, tokens.usd_decimals, tokens.krw_decimals)

    def snapshot(self, now: float) -> dict[str, Any]:
        tokens = self.desk.tokens
        state = self.venue.state()
        rate, updated_at = self.desk.ref_rate()
        pool_rate = fxmath.pool_rate_e18(state.reserve_usd, state.reserve_krw, tokens.usd_decimals, tokens.krw_decimals)
        balances = self.desk.balances()
        return {
            "ref_rate": fxmath.from_rate_e18(rate),
            "ref_rate_age_s": round(now - updated_at, 1),
            "pool_rate": fxmath.from_rate_e18(pool_rate),
            "deviation_bps": round(fxmath.deviation_bps(pool_rate, rate), 2),
            "usd_balance": balances.usd / tokens.usd_unit,
            "krw_balance": balances.krw / tokens.krw_unit,
            "nav_usd": self.nav_usd() / tokens.usd_unit,
            "realized_profit_usd": self.realized_profit_usd / tokens.usd_unit,
            "remaining_daily_usd": self.desk.remaining_daily_usd(now) / tokens.usd_unit,
            "trades": self.trade_count,
            "refusals": self.refusal_count,
            "paused": self.desk.paused(),
        }

    # ------------------------------------------------------------------ spread capture

    def tick(self, now: float) -> dict[str, Any]:
        """One pass of the monitoring loop. Returns the journal entry describing the outcome."""
        ref = self.sync_rate(now)
        if self.desk.paused():
            return self.journal.record(now, "halted", reason="desk is paused")

        tokens = self.desk.tokens
        state = self.venue.state()
        pool_rate = fxmath.pool_rate_e18(state.reserve_usd, state.reserve_krw, tokens.usd_decimals, tokens.krw_decimals)
        deviation = round(fxmath.deviation_bps(pool_rate, ref), 2)

        plan = fxmath.optimal_arb(
            state.reserve_usd, state.reserve_krw, ref, tokens.usd_decimals, tokens.krw_decimals, state.fee_bps
        )
        if plan is None:
            return self.journal.record(now, "idle", deviation_bps=deviation, reason="inside the no-arbitrage band")

        usd_to_krw = plan.usd_to_krw
        amount_in = self._clamp_arb(usd_to_krw, plan.amount_in, ref, now)
        trade_usd = amount_in if usd_to_krw else self._krw_to_usd(amount_in, ref)
        if trade_usd < self.config.min_trade_usd:
            return self._refuse(now, deviation, "size below the minimum after applying limits")

        quote = self.venue.quote(usd_to_krw, amount_in)
        expected_profit = fxmath.trade_profit_usd(
            usd_to_krw, amount_in, quote, ref, tokens.usd_decimals, tokens.krw_decimals
        )
        edge_bps = expected_profit * BPS / trade_usd
        if edge_bps < self.config.min_edge_bps:
            return self._refuse(now, deviation, f"edge {edge_bps:.1f} bps below the {self.config.min_edge_bps} bps minimum")

        floor = self._guard_floor(usd_to_krw, amount_in, ref)
        if quote < floor:
            return self._refuse(now, deviation, "venue price outside the deviation guard")
        min_out = max(floor, quote * (BPS - self.config.slippage_bps) // BPS)

        try:
            amount_out = self.desk.swap(usd_to_krw, amount_in, min_out, now)
        except (DeskError, VenueError) as exc:
            return self.journal.record(now, "error", action="swap", reason=str(exc))

        profit = fxmath.trade_profit_usd(usd_to_krw, amount_in, amount_out, ref, tokens.usd_decimals, tokens.krw_decimals)
        self.realized_profit_usd += profit
        self.trade_count += 1
        entry = self.journal.record(
            now,
            "trade",
            side="buy_krw" if usd_to_krw else "sell_krw",
            amount_in=amount_in,
            amount_out=amount_out,
            trade_usd=trade_usd / tokens.usd_unit,
            profit_usd=profit / tokens.usd_unit,
            deviation_bps=deviation,
            reason=f"pool {abs(deviation):.1f} bps {'above' if deviation > 0 else 'below'} the reference rate",
        )
        if self.desk.paused():
            self.journal.record(now, "halted", reason="drawdown breaker tripped")
        return entry

    # ------------------------------------------------------------------ invoice conversion

    def convert_invoice(
        self,
        invoice_id: str,
        now: float,
        slice_interval_s: float = 0.0,
        between_slices: Callable[[float], None] | None = None,
    ) -> ConversionReport:
        """Convert the remaining USD of a paid invoice into KRW for the seller, slice by slice."""
        tokens = self.desk.tokens
        report = ConversionReport(invoice_id, self.registry.remaining_usd(invoice_id))

        status = self.registry.status(invoice_id)
        if status != "paid":
            report.stopped_reason = f"invoice is {status}, not paid"
            self.journal.record(now, "refuse", action="fill", invoice=invoice_id, reason=report.stopped_reason)
            return report

        clock = now
        while True:
            remaining = self.registry.remaining_usd(invoice_id)
            if remaining == 0:
                break
            if report.slices and between_slices:
                between_slices(clock)

            ref = self.sync_rate(clock)
            stop = self._fill_blocker(clock)
            if stop:
                report.stopped_reason = stop
                break

            usd_in = self._next_slice(remaining, ref, clock)
            if usd_in == 0:
                report.stopped_reason = "venue price outside the deviation guard"
                break

            quote = self.venue.quote(True, usd_in)
            floor = self._guard_floor(True, usd_in, ref)
            min_out = max(floor, quote * (BPS - self.config.slippage_bps) // BPS)
            try:
                krw_out = self.desk.fill_invoice(invoice_id, usd_in, min_out, clock)
            except (DeskError, VenueError) as exc:
                report.stopped_reason = str(exc)
                break

            ref_out = fxmath.usd_to_krw_at_ref(usd_in, ref, tokens.usd_decimals, tokens.krw_decimals)
            slice_entry = {
                "usd_in": usd_in / tokens.usd_unit,
                "krw_out": krw_out / tokens.krw_unit,
                "rate": round((krw_out / tokens.krw_unit) / (usd_in / tokens.usd_unit), 4),
                "shortfall_bps": round((ref_out - krw_out) * BPS / ref_out, 2),
            }
            report.slices.append(slice_entry)
            report.usd_filled += usd_in
            report.krw_delivered += krw_out
            self.journal.record(clock, "fill", invoice=invoice_id, **slice_entry)
            clock += slice_interval_s

        report.complete = self.registry.status(invoice_id) == "settled"
        if report.stopped_reason:
            self.refusal_count += 1
            self.journal.record(clock, "refuse", action="fill", invoice=invoice_id, reason=report.stopped_reason)
        return report

    # ------------------------------------------------------------------ internals

    def _krw_to_usd(self, krw_amount: int, ref: int) -> int:
        tokens = self.desk.tokens
        return fxmath.krw_to_usd_at_ref(krw_amount, ref, tokens.usd_decimals, tokens.krw_decimals)

    def _usd_to_krw(self, usd_amount: int, ref: int) -> int:
        tokens = self.desk.tokens
        return fxmath.usd_to_krw_at_ref(usd_amount, ref, tokens.usd_decimals, tokens.krw_decimals)

    def _guard_floor(self, usd_to_krw: bool, amount_in: int, ref: int) -> int:
        ref_out = self._usd_to_krw(amount_in, ref) if usd_to_krw else self._krw_to_usd(amount_in, ref)
        return fxmath.guard_floor(ref_out, self.desk.limits().max_deviation_bps)

    def _refuse(self, now: float, deviation: float, reason: str) -> dict[str, Any]:
        self.refusal_count += 1
        return self.journal.record(now, "refuse", action="swap", deviation_bps=deviation, reason=reason)

    def _clamp_arb(self, usd_to_krw: bool, optimal_in: int, ref: int, now: float) -> int:
        """Largest input the limits, the inventory and the pool-share cap allow."""
        limits = self.desk.limits()
        balances = self.desk.balances()
        state = self.venue.state()
        share = self.config.max_pool_share_bps
        cap_usd = min(limits.per_trade_cap_usd, self.desk.remaining_daily_usd(now))
        if usd_to_krw:
            caps = [cap_usd, balances.usd - self.config.min_usd_reserve, state.reserve_usd * share // BPS]
        else:
            caps = [
                self._usd_to_krw(cap_usd, ref),
                balances.krw - self.config.min_krw_reserve,
                state.reserve_krw * share // BPS,
            ]
        return max(min(int(optimal_in * self.config.arb_fraction), *caps), 0)

    def _fill_blocker(self, now: float) -> str:
        if self.desk.paused():
            return "desk is paused"
        if self.desk.remaining_daily_usd(now) == 0:
            return "daily cap reached"
        if self.desk.balances().usd == 0:
            return "no USD inventory"
        return ""

    def _next_slice(self, remaining_usd: int, ref: int, now: float) -> int:
        """Largest USD slice that fits the limits and still clears the deviation guard.

        The size is found by bisection on the venue's own quotes, so it works for any venue.
        Returns 0 when even a small slice would breach the guard.
        """
        limits = self.desk.limits()
        state = self.venue.state()
        cap = min(
            remaining_usd,
            limits.per_trade_cap_usd,
            self.desk.remaining_daily_usd(now),
            self.desk.balances().usd,
            max(state.reserve_usd * self.config.max_pool_share_bps // BPS, 1),
        )
        if cap <= 0:
            return 0

        buffer = self.config.guard_buffer_bps

        def clears(usd_in: int) -> bool:
            ref_out = self._usd_to_krw(usd_in, ref)
            needed = fxmath.guard_floor(ref_out, max(limits.max_deviation_bps - buffer, 0))
            return self.venue.quote(True, usd_in) >= needed

        if clears(cap):
            return cap
        probe = min(cap, max(self.config.min_trade_usd, 1))
        if not clears(probe):
            return 0
        low, high = probe, cap  # clears(low) is True, clears(high) is False
        for _ in range(24):
            if high - low <= max(low // 1_000, 1):
                break
            mid = (low + high) // 2
            if clears(mid):
                low = mid
            else:
                high = mid
        return low
