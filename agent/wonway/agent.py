"""WonWay FX agent.

Three jobs, one loop:

1. Spread capture. When the tKRW/USD pool drifts away from the real KRW/USD rate by more
   than fees, the agent trades the gap, sized to what is optimal and what the limits allow.
2. Invoice conversion. The USD side of a paid invoice is turned into KRW for the seller:
   from desk inventory at the reference rate minus a small quoted spread when the desk
   holds enough KRW, otherwise on the venue in slices that stay inside the on-chain guard.
3. Inventory rebalancing. When the KRW share of the desk drifts outside its target band,
   the agent restores it on the venue, but only at an acceptable cost.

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

BUY_KRW = "buy_krw"
SELL_KRW = "sell_krw"


@dataclass
class AgentConfig:
    min_edge_bps: float = 5.0  # minimum expected profit, in bps of the trade value
    slippage_bps: int = 10  # tolerance below the quoted output for minOut
    arb_fraction: float = 1.0  # share of the optimal arbitrage size to trade
    max_pool_share_bps: int = 200  # a trade never takes more than this share of a reserve
    min_trade_usd: int = 10 * 10**6  # ignore amounts worth less than this (USD token units)
    min_usd_reserve: int = 0  # inventory that spread and rebalance trades leave untouched
    min_krw_reserve: int = 0
    guard_buffer_bps: int = 10  # safety margin kept inside the deviation guard
    rate_push_bps: float = 1.0  # push the rate on-chain when it moved at least this much
    rate_refresh_s: float = 300.0  # ... or when the on-chain rate is this old
    prefer_internal_fill: bool = True  # pay invoices from desk inventory when possible
    desk_spread_bps: int = 20  # spread the desk keeps on an inventory fill
    target_krw_share_bps: int = 5_000  # target KRW share of desk NAV
    rebalance_band_bps: int = 1_000  # tolerated drift around the target
    max_rebalance_cost_bps: int = 60  # worst execution vs reference accepted when rebalancing
    soft_per_trade_cap_usd: int | None = None  # agent-side size cap; can only tighten the on-chain cap
    tick_interval_s: float = 15.0  # how often the monitoring loop runs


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
        self.realized_profit_usd = 0  # spread-capture trades, marked at the reference rate
        self.spread_income_usd = 0  # spread kept on inventory fills
        self.rebalance_cost_usd = 0  # execution cost paid to restore the inventory mix
        self.trade_count = 0
        self.rebalance_count = 0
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
        balances = self.desk.balances()
        rate, _ = self.desk.ref_rate()
        return balances.usd + self._krw_to_usd(balances.krw, rate)

    def krw_share_bps(self, ref: int | None = None) -> int:
        """KRW share of desk NAV in basis points (5,000 = balanced)."""
        rate = ref if ref is not None else self.desk.ref_rate()[0]
        balances = self.desk.balances()
        krw_value = self._krw_to_usd(balances.krw, rate)
        nav = balances.usd + krw_value
        return krw_value * BPS // nav if nav else self.config.target_krw_share_bps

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
            "krw_share_bps": self.krw_share_bps(rate),
            "nav_usd": self.nav_usd() / tokens.usd_unit,
            "realized_profit_usd": self.realized_profit_usd / tokens.usd_unit,
            "spread_income_usd": self.spread_income_usd / tokens.usd_unit,
            "rebalance_cost_usd": self.rebalance_cost_usd / tokens.usd_unit,
            "remaining_daily_usd": self.desk.remaining_daily_usd(now) / tokens.usd_unit,
            "trades": self.trade_count,
            "rebalances": self.rebalance_count,
            "refusals": self.refusal_count,
            "paused": self.desk.paused(),
        }

    # ------------------------------------------------------------------ main loop

    def tick(self, now: float) -> dict[str, Any]:
        """One pass of the monitoring loop. Returns the journal entry describing the outcome."""
        ref = self.sync_rate(now)
        if self.desk.paused():
            return self.journal.record(now, "halted", reason="desk is paused")

        need = self._inventory_need(ref)
        entry = self._capture_spread(now, ref, need)
        if entry["kind"] == "trade" or need is None:
            return entry
        return self._rebalance(now, ref, need)

    # ------------------------------------------------------------------ spread capture

    def _capture_spread(self, now: float, ref: int, need: str | None) -> dict[str, Any]:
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
        if need is not None and (need == BUY_KRW) != usd_to_krw:
            return self.journal.record(
                now, "idle", deviation_bps=deviation, reason="spread trade would worsen the inventory skew"
            )

        amount_in = self._clamp_arb(usd_to_krw, plan.amount_in, ref, now)
        trade_usd = amount_in if usd_to_krw else self._krw_to_usd(amount_in, ref)
        if trade_usd < self.config.min_trade_usd:
            return self._refuse(now, "swap", "size below the minimum after applying limits", deviation_bps=deviation)

        quote = self.venue.quote(usd_to_krw, amount_in)
        expected_profit = fxmath.trade_profit_usd(
            usd_to_krw, amount_in, quote, ref, tokens.usd_decimals, tokens.krw_decimals
        )
        edge_bps = expected_profit * BPS / trade_usd
        if edge_bps < self.config.min_edge_bps:
            reason = f"edge {edge_bps:.1f} bps below the {self.config.min_edge_bps} bps minimum"
            return self._refuse(now, "swap", reason, deviation_bps=deviation)

        floor = self._guard_floor(usd_to_krw, amount_in, ref)
        if quote < floor:
            return self._refuse(now, "swap", "venue price outside the deviation guard", deviation_bps=deviation)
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
            side=BUY_KRW if usd_to_krw else SELL_KRW,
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

    # ------------------------------------------------------------------ inventory rebalancing

    def _inventory_need(self, ref: int) -> str | None:
        share = self.krw_share_bps(ref)
        target, band = self.config.target_krw_share_bps, self.config.rebalance_band_bps
        if share < target - band:
            return BUY_KRW
        if share > target + band:
            return SELL_KRW
        return None

    def _rebalance(self, now: float, ref: int, need: str) -> dict[str, Any]:
        tokens = self.desk.tokens
        limits = self.desk.limits()
        balances = self.desk.balances()
        state = self.venue.state()
        usd_to_krw = need == BUY_KRW
        share = self.krw_share_bps(ref)

        krw_value = self._krw_to_usd(balances.krw, ref)
        nav = balances.usd + krw_value
        gap_usd = abs(nav * self.config.target_krw_share_bps // BPS - krw_value)
        cap_usd = min(gap_usd, self._per_trade_cap(), self.desk.remaining_daily_usd(now))
        pool_share = self.config.max_pool_share_bps
        if usd_to_krw:
            cap_in = min(cap_usd, balances.usd - self.config.min_usd_reserve, state.reserve_usd * pool_share // BPS)
        else:
            cap_in = min(
                self._usd_to_krw(cap_usd, ref),
                balances.krw - self.config.min_krw_reserve,
                state.reserve_krw * pool_share // BPS,
            )

        max_cost = min(self.config.max_rebalance_cost_bps, max(limits.max_deviation_bps - self.config.guard_buffer_bps, 0))
        amount_in = self._guarded_size(usd_to_krw, cap_in, ref, max_cost)
        trade_usd = amount_in if usd_to_krw else self._krw_to_usd(amount_in, ref)
        if trade_usd < self.config.min_trade_usd:
            reason = f"rebalancing would cost more than {max_cost} bps or exceeds the limits"
            return self._refuse(now, "rebalance", reason, krw_share_bps=share)

        quote = self.venue.quote(usd_to_krw, amount_in)
        min_out = max(self._guard_floor(usd_to_krw, amount_in, ref), quote * (BPS - self.config.slippage_bps) // BPS)
        try:
            amount_out = self.desk.swap(usd_to_krw, amount_in, min_out, now)
        except (DeskError, VenueError) as exc:
            return self.journal.record(now, "error", action="rebalance", reason=str(exc))

        cost = -fxmath.trade_profit_usd(usd_to_krw, amount_in, amount_out, ref, tokens.usd_decimals, tokens.krw_decimals)
        self.rebalance_cost_usd += cost
        self.rebalance_count += 1
        return self.journal.record(
            now,
            "rebalance",
            side=need,
            amount_in=amount_in,
            amount_out=amount_out,
            trade_usd=trade_usd / tokens.usd_unit,
            cost_usd=cost / tokens.usd_unit,
            cost_bps=round(cost * BPS / trade_usd, 2),
            krw_share_bps=share,
            reason=f"KRW share {share / 100:.1f}% outside the target band",
        )

    # ------------------------------------------------------------------ invoice conversion

    def convert_invoice(
        self,
        invoice_id: str,
        now: float,
        slice_interval_s: float = 0.0,
        between_slices: Callable[[float], Any] | None = None,
    ) -> ConversionReport:
        """Convert the remaining USD of a paid invoice into KRW for the seller, slice by slice."""
        tokens = self.desk.tokens
        report = ConversionReport(invoice_id, self.registry.remaining_usd(invoice_id))

        status = self.registry.status(invoice_id)
        if status != "paid":
            report.stopped_reason = f"invoice is {status}, not paid"
            self._refuse(now, "fill", report.stopped_reason, invoice=invoice_id)
            return report

        clock = now
        while True:
            remaining = self.registry.remaining_usd(invoice_id)
            if remaining == 0:
                break
            if report.slices and between_slices:
                between_slices(clock)

            ref = self.sync_rate(clock)
            route, usd_in, krw_quote, blocker = self._plan_fill(remaining, ref, clock)
            if blocker:
                report.stopped_reason = blocker
                break

            try:
                if route == "inventory":
                    krw_out = self.desk.fill_invoice_internal(invoice_id, usd_in, krw_quote, clock)
                else:
                    quote = self.venue.quote(True, usd_in)
                    floor = self._guard_floor(True, usd_in, ref)
                    min_out = max(floor, quote * (BPS - self.config.slippage_bps) // BPS)
                    krw_out = self.desk.fill_invoice(invoice_id, usd_in, min_out, clock)
            except (DeskError, VenueError) as exc:
                report.stopped_reason = str(exc)
                break

            ref_out = self._usd_to_krw(usd_in, ref)
            if route == "inventory":
                self.spread_income_usd += usd_in - self._krw_to_usd(krw_out, ref)
            slice_entry = {
                "route": route,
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
            self._refuse(clock, "fill", report.stopped_reason, invoice=invoice_id)
        return report

    def _plan_fill(self, remaining_usd: int, ref: int, now: float) -> tuple[str, int, int, str]:
        """Choose the route and size of the next slice: (route, usd_in, krw_quote, blocker)."""
        if self.desk.paused():
            return "", 0, 0, "desk is paused"
        limits = self.desk.limits()
        cap_usd = min(remaining_usd, self._per_trade_cap(), self.desk.remaining_daily_usd(now))
        if cap_usd <= 0:
            return "", 0, 0, "daily cap reached"
        balances = self.desk.balances()

        if self.config.prefer_internal_fill:
            keep = BPS - min(self.config.desk_spread_bps, limits.max_deviation_bps)
            available = balances.krw - self.config.min_krw_reserve
            krw_quote = self._usd_to_krw(cap_usd, ref) * keep // BPS
            if 0 < krw_quote <= available:
                return "inventory", cap_usd, krw_quote, ""
            # Not enough KRW for the whole slice: pay what the inventory covers, then use the venue.
            usd_cover = min(self._krw_to_usd(max(available, 0), ref) * BPS // keep, cap_usd)
            krw_quote = self._usd_to_krw(usd_cover, ref) * keep // BPS
            if usd_cover >= self.config.min_trade_usd and 0 < krw_quote <= available:
                return "inventory", usd_cover, krw_quote, ""

        if balances.usd <= 0:
            return "", 0, 0, "no USD inventory"
        state = self.venue.state()
        cap_in = min(cap_usd, balances.usd, max(state.reserve_usd * self.config.max_pool_share_bps // BPS, 1))
        usd_in = self._guarded_size(True, cap_in, ref, max(limits.max_deviation_bps - self.config.guard_buffer_bps, 0))
        if usd_in == 0:
            return "", 0, 0, "venue price outside the deviation guard"
        return "venue", usd_in, 0, ""

    # ------------------------------------------------------------------ internals

    def _krw_to_usd(self, krw_amount: int, ref: int) -> int:
        tokens = self.desk.tokens
        return fxmath.krw_to_usd_at_ref(krw_amount, ref, tokens.usd_decimals, tokens.krw_decimals)

    def _usd_to_krw(self, usd_amount: int, ref: int) -> int:
        tokens = self.desk.tokens
        return fxmath.usd_to_krw_at_ref(usd_amount, ref, tokens.usd_decimals, tokens.krw_decimals)

    def _ref_out(self, usd_to_krw: bool, amount_in: int, ref: int) -> int:
        return self._usd_to_krw(amount_in, ref) if usd_to_krw else self._krw_to_usd(amount_in, ref)

    def _guard_floor(self, usd_to_krw: bool, amount_in: int, ref: int) -> int:
        return fxmath.guard_floor(self._ref_out(usd_to_krw, amount_in, ref), self.desk.limits().max_deviation_bps)

    def _per_trade_cap(self) -> int:
        on_chain = self.desk.limits().per_trade_cap_usd
        soft = self.config.soft_per_trade_cap_usd
        return min(on_chain, soft) if soft else on_chain

    def _refuse(self, now: float, action: str, reason: str, **fields: Any) -> dict[str, Any]:
        self.refusal_count += 1
        return self.journal.record(now, "refuse", action=action, reason=reason, **fields)

    def _clamp_arb(self, usd_to_krw: bool, optimal_in: int, ref: int, now: float) -> int:
        """Largest input the limits, the inventory and the pool-share cap allow."""
        limits = self.desk.limits()
        balances = self.desk.balances()
        state = self.venue.state()
        share = self.config.max_pool_share_bps
        cap_usd = min(self._per_trade_cap(), self.desk.remaining_daily_usd(now))
        if usd_to_krw:
            caps = [cap_usd, balances.usd - self.config.min_usd_reserve, state.reserve_usd * share // BPS]
        else:
            caps = [
                self._usd_to_krw(cap_usd, ref),
                balances.krw - self.config.min_krw_reserve,
                state.reserve_krw * share // BPS,
            ]
        return max(min(int(optimal_in * self.config.arb_fraction), *caps), 0)

    def _guarded_size(self, usd_to_krw: bool, cap_in: int, ref: int, max_shortfall_bps: int) -> int:
        """Largest input up to `cap_in` whose execution stays within `max_shortfall_bps` of the
        reference rate. Found by bisection on the venue's own quotes, so it works for any venue.
        Returns 0 when even a small trade would be worse than that.
        """
        if cap_in <= 0:
            return 0

        def clears(amount_in: int) -> bool:
            needed = fxmath.guard_floor(self._ref_out(usd_to_krw, amount_in, ref), max_shortfall_bps)
            return self.venue.quote(usd_to_krw, amount_in) >= needed

        if clears(cap_in):
            return cap_in
        smallest = self.config.min_trade_usd if usd_to_krw else self._usd_to_krw(self.config.min_trade_usd, ref)
        probe = min(cap_in, max(smallest, 1))
        if not clears(probe):
            return 0
        low, high = probe, cap_in  # clears(low) is True, clears(high) is False
        for _ in range(24):
            if high - low <= max(low // 1_000, 1):
                break
            mid = (low + high) // 2
            if clears(mid):
                low = mid
            else:
                high = mid
        return low
