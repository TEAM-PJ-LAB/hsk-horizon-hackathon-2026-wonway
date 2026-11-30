from types import SimpleNamespace

import pytest

from wonway import fxmath
from wonway.agent import AgentConfig, FxAgent
from wonway.fxmath import to_rate_e18
from wonway.ports import Balances, DeskError, VenueError
from wonway.rates import RateFeed, StaticRateProvider
from wonway.risk import DAY_SECONDS, RiskLimits
from wonway.sim import SimDesk, SimRegistry, SimVenue

USD = 10**6
KRW = 10**18
NOW = 1_800_000_000.0


def make_world(
    ref=1400.0,
    limits=None,
    config=None,
    pool_usd=1_000_000,
    pool_krw=1_400_000_000,
    desk_usd=100_000,
    desk_krw=140_000_000,
    feed_max_jump_bps=500,
):
    venue = SimVenue(pool_usd * USD, pool_krw * KRW)
    registry = SimRegistry()
    provider = StaticRateProvider(ref)
    feed = RateFeed([provider], cache_ttl_s=0, max_jump_bps=feed_max_jump_bps)
    desk = SimDesk(
        venue,
        registry,
        limits or RiskLimits(per_trade_cap_usd=10_000 * USD, daily_cap_usd=50_000 * USD),
        to_rate_e18(ref),
        NOW,
        usd=desk_usd * USD,
        krw=desk_krw * KRW,
    )
    agent = FxAgent(feed, venue, desk, registry, config=config)
    return SimpleNamespace(venue=venue, registry=registry, provider=provider, feed=feed, desk=desk, agent=agent)


def paid_invoice(world, usd_amount, nonce=1, now=NOW):
    invoice_id = world.registry.register_invoice("seller", "terms-hash", usd_amount * USD, now + 3600, nonce, now)
    world.registry.attest_payment(invoice_id, f"hsp-payment-{nonce}", "buyer", now)
    return invoice_id


def run_until_quiet(world, start, max_ticks=20):
    entries = []
    for i in range(max_ticks):
        entry = world.agent.tick(start + i * 15)
        entries.append(entry)
        if entry["kind"] != "trade":
            break
    return entries


# --------------------------------------------------------------------------- spread capture


def test_agent_stays_idle_when_the_pool_matches_the_reference_rate():
    world = make_world()
    entry = world.agent.tick(NOW)
    assert entry["kind"] == "idle"
    assert entry["deviation_bps"] == 0
    assert world.agent.trade_count == 0


def test_agent_buys_krw_when_the_pool_sells_it_below_the_reference_rate():
    world = make_world()
    world.provider.set(1380)  # KRW strengthened; the pool still pays ~1,400 KRW per USD
    nav_before = world.agent.nav_usd()  # marked at the old on-chain rate

    entry = world.agent.tick(NOW + 1)
    assert entry["kind"] == "trade"
    assert entry["side"] == "buy_krw"
    assert entry["profit_usd"] > 0
    assert world.desk.ref_rate()[0] == to_rate_e18(1380)
    assert world.agent.nav_usd() > nav_before

    entries = run_until_quiet(world, NOW + 20)
    assert entries[-1]["kind"] in ("idle", "refuse")
    state = world.venue.state()
    pool_rate = fxmath.pool_rate_e18(state.reserve_usd, state.reserve_krw, 6, 18)
    # The gap is closed down to the pool's own 0.30% fee band.
    assert abs(fxmath.deviation_bps(pool_rate, to_rate_e18(1380))) <= 31
    assert world.agent.realized_profit_usd > 0
    assert not world.desk.paused()


def test_agent_sells_krw_when_the_pool_overpays_for_it():
    world = make_world()
    world.provider.set(1420)
    entry = world.agent.tick(NOW + 1)
    assert entry["kind"] == "trade"
    assert entry["side"] == "sell_krw"
    assert entry["profit_usd"] > 0
    assert world.desk.balances().usd > 100_000 * USD
    assert world.desk.balances().krw < 140_000_000 * KRW


def test_trades_never_exceed_the_per_trade_cap_and_each_one_is_profitable():
    world = make_world()
    world.provider.set(1350)  # optimal size (~16.9k USD) is above the 10k cap
    entries = run_until_quiet(world, NOW + 1)
    trades = [e for e in entries if e["kind"] == "trade"]
    assert len(trades) >= 2
    assert trades[0]["trade_usd"] == 10_000
    assert all(t["trade_usd"] <= 10_000 for t in trades)
    assert all(t["profit_usd"] > 0 for t in trades)
    assert world.agent.trade_count == len(trades)


def test_agent_refuses_trades_whose_edge_is_below_the_minimum():
    world = make_world(config=AgentConfig(min_edge_bps=60))
    world.provider.set(1385)  # ~39 bps of edge after fees
    entry = world.agent.tick(NOW + 1)
    assert entry["kind"] == "refuse"
    assert "edge" in entry["reason"]
    assert world.agent.refusal_count == 1
    assert world.desk.balances().usd == 100_000 * USD


def test_agent_respects_the_daily_cap_and_trades_again_the_next_day():
    limits = RiskLimits(per_trade_cap_usd=10_000 * USD, daily_cap_usd=10_000 * USD)
    world = make_world(limits=limits)
    world.provider.set(1350)

    assert world.agent.tick(NOW + 1)["kind"] == "trade"
    assert world.desk.remaining_daily_usd(NOW + 2) == 0
    blocked = world.agent.tick(NOW + 2)
    assert blocked["kind"] == "refuse"
    assert "minimum" in blocked["reason"]

    tomorrow = NOW + DAY_SECONDS
    assert world.agent.tick(tomorrow)["kind"] == "trade"


def test_agent_keeps_the_configured_inventory_reserve():
    world = make_world(config=AgentConfig(min_usd_reserve=100_000 * USD))
    world.provider.set(1380)
    entry = world.agent.tick(NOW + 1)
    assert entry["kind"] == "refuse"
    assert world.desk.balances().usd == 100_000 * USD


def test_desk_rejects_a_rate_jump_and_the_agent_records_it():
    world = make_world(feed_max_jump_bps=5_000)  # let the feed pass it so the desk guard is exercised
    world.provider.set(1500)  # +7.1% in one step, above the desk's 5% jump guard
    world.agent.sync_rate(NOW + 1)
    assert world.desk.ref_rate()[0] == to_rate_e18(1400)
    rejected = world.agent.journal.of_kind("rate_rejected")
    assert len(rejected) == 1 and "RateJumpTooLarge" in rejected[0]["reason"]


def test_feed_sanity_band_filters_a_bad_tick_before_it_reaches_the_desk():
    world = make_world()
    world.agent.sync_rate(NOW)  # the feed now holds 1,400 as its last good quote
    world.provider.set(1500)
    world.agent.sync_rate(NOW + 1)
    assert world.desk.ref_rate()[0] == to_rate_e18(1400)
    assert world.agent.journal.of_kind("rate_rejected") == []
    assert "jump" in world.feed.errors[0]


def test_drawdown_breaker_halts_the_agent():
    world = make_world(feed_max_jump_bps=5_000)
    # KRW weakens sharply: the desk's KRW inventory is suddenly worth 3.3% less.
    world.desk.force_set_rate(to_rate_e18(1500), NOW)
    world.provider.set(1500)

    entry = world.agent.tick(NOW + 1)
    assert entry["kind"] == "trade"  # the trade itself is fine; the breaker trips right after it
    assert world.desk.paused()
    assert any("drawdown" in e["reason"] for e in world.agent.journal.of_kind("halted"))

    assert world.agent.tick(NOW + 2)["kind"] == "halted"
    trades_before = world.agent.trade_count
    world.agent.tick(NOW + 3)
    assert world.agent.trade_count == trades_before


def test_snapshot_reports_the_desk_state():
    world = make_world()
    snap = world.agent.snapshot(NOW + 30)
    assert snap["ref_rate"] == 1400.0
    assert snap["pool_rate"] == 1400.0
    assert snap["deviation_bps"] == 0
    assert snap["usd_balance"] == 100_000
    assert snap["krw_balance"] == 140_000_000
    assert snap["nav_usd"] == 200_000
    assert snap["remaining_daily_usd"] == 50_000
    assert snap["ref_rate_age_s"] == 30
    assert snap["paused"] is False


# --------------------------------------------------------------------------- invoice conversion


def test_invoice_is_converted_in_guarded_slices_and_settled():
    limits = RiskLimits(per_trade_cap_usd=10_000 * USD, daily_cap_usd=200_000 * USD)
    world = make_world(limits=limits, config=AgentConfig(prefer_internal_fill=False))
    invoice_id = paid_invoice(world, 20_000)

    report = world.agent.convert_invoice(invoice_id, NOW + 1, slice_interval_s=5, between_slices=world.agent.tick)

    assert report.complete
    assert report.stopped_reason == ""
    assert report.usd_filled == 20_000 * USD
    assert world.registry.status(invoice_id) == "settled"
    assert world.registry.remaining_usd(invoice_id) == 0
    assert world.desk.payouts["seller"] == report.krw_delivered
    assert len(report.slices) >= 4

    # Every slice clears the 1% on-chain guard, and so does the invoice as a whole.
    assert all(0 < s["shortfall_bps"] <= 100 for s in report.slices)
    assert report.krw_delivered >= 20_000 * 1400 * KRW * 99 // 100
    assert report.krw_delivered < 20_000 * 1400 * KRW

    # Paying sellers is not a loss, and rebalancing the pool earned the desk a spread.
    assert not world.desk.paused()
    assert world.agent.realized_profit_usd > 0
    assert len(world.agent.journal.of_kind("fill")) == len(report.slices)


def test_conversion_pauses_at_the_guard_and_resumes_after_the_pool_recovers():
    world = make_world(config=AgentConfig(prefer_internal_fill=False))
    invoice_id = paid_invoice(world, 20_000)

    first = world.agent.convert_invoice(invoice_id, NOW + 1)  # no rebalancing between slices
    assert not first.complete
    assert len(first.slices) == 1
    assert first.stopped_reason == "venue price outside the deviation guard"
    assert world.registry.status(invoice_id) == "paid"
    assert 6_000 * USD < first.usd_filled < 6_100 * USD  # largest slice inside the guard

    assert world.agent.tick(NOW + 10)["kind"] == "trade"  # the agent sells KRW back into the pool
    second = world.agent.convert_invoice(invoice_id, NOW + 20)
    assert len(second.slices) == 1
    assert world.registry.remaining_usd(invoice_id) == 20_000 * USD - first.usd_filled - second.usd_filled


@pytest.mark.parametrize("prepare,expected", [("register", "open"), ("none", "none")])
def test_conversion_refuses_invoices_that_are_not_paid(prepare, expected):
    world = make_world()
    invoice_id = "0xmissing"
    if prepare == "register":
        invoice_id = world.registry.register_invoice("seller", "t", 1_000 * USD, NOW + 3600, 1, NOW)
    report = world.agent.convert_invoice(invoice_id, NOW + 1)
    assert report.slices == []
    assert report.stopped_reason == f"invoice is {expected}, not paid"
    assert world.agent.journal.of_kind("refuse")


def test_conversion_stops_at_the_daily_cap_and_continues_on_later_days():
    limits = RiskLimits(per_trade_cap_usd=8_000 * USD, daily_cap_usd=8_000 * USD)
    # A deep pool, so only the daily cap can stop the conversion.
    world = make_world(limits=limits, pool_usd=100_000_000, pool_krw=140_000_000_000)
    invoice_id = paid_invoice(world, 20_000)

    day1 = world.agent.convert_invoice(invoice_id, NOW + 1)
    assert day1.usd_filled == 8_000 * USD
    assert day1.stopped_reason == "daily cap reached"
    assert world.registry.status(invoice_id) == "paid"

    day2 = world.agent.convert_invoice(invoice_id, NOW + DAY_SECONDS)
    assert day2.usd_filled == 8_000 * USD and not day2.complete

    day3 = world.agent.convert_invoice(invoice_id, NOW + 2 * DAY_SECONDS)
    assert day3.usd_filled == 4_000 * USD
    assert day3.complete and day3.stopped_reason == ""
    assert world.registry.status(invoice_id) == "settled"


def test_invoice_is_paid_from_desk_inventory_at_the_quoted_spread():
    world = make_world()
    invoice_id = paid_invoice(world, 20_000)
    reserves = world.venue.state()

    report = world.agent.convert_invoice(invoice_id, NOW + 1)

    assert report.complete and report.stopped_reason == ""
    assert [s["route"] for s in report.slices] == ["inventory", "inventory"]
    assert all(s["shortfall_bps"] == 20 for s in report.slices)
    # 20,000 USD at 1,400 KRW/USD minus the 20 bps desk spread.
    assert report.krw_delivered == 27_944_000 * KRW
    assert world.desk.payouts["seller"] == 27_944_000 * KRW
    assert world.desk.balances() == Balances(100_000 * USD, (140_000_000 - 27_944_000) * KRW)
    assert world.venue.state() == reserves  # the venue was not touched

    assert world.agent.spread_income_usd == 40 * USD
    assert world.agent.snapshot(NOW + 2)["spread_income_usd"] == 40
    assert not world.desk.paused()
    assert world.desk.nav_usd() == world.desk.peak_nav_usd() == 180_040 * USD


def test_conversion_falls_back_to_the_venue_when_krw_inventory_runs_out():
    world = make_world(desk_krw=7_000_000)  # worth 5,000 USD at the reference rate
    invoice_id = paid_invoice(world, 8_000)

    report = world.agent.convert_invoice(invoice_id, NOW + 1)

    assert report.complete
    assert [s["route"] for s in report.slices] == ["inventory", "venue"]
    assert report.slices[0]["shortfall_bps"] == 20
    assert 20 < report.slices[1]["shortfall_bps"] <= 100
    assert world.desk.balances().krw < 1 * KRW  # the KRW inventory was used up first
    assert world.desk.balances().usd < 100_000 * USD  # the rest was bought on the venue
    assert world.desk.payouts["seller"] == report.krw_delivered


def test_sim_desk_bounds_inventory_fills_like_the_contract():
    world = make_world()
    invoice_id = paid_invoice(world, 3_000)
    ref_out = 1_400_000 * KRW
    floor = fxmath.guard_floor(ref_out, 100)

    with pytest.raises(DeskError, match="MinOutBelowGuard"):
        world.desk.fill_invoice_internal(invoice_id, 1_000 * USD, floor - 1, NOW)
    with pytest.raises(DeskError, match="AboveReference"):
        world.desk.fill_invoice_internal(invoice_id, 1_000 * USD, ref_out + 1, NOW)
    with pytest.raises(DeskError, match="Overfill"):
        world.desk.fill_invoice_internal(invoice_id, 3_001 * USD, ref_out, NOW)
    with pytest.raises(DeskError, match="WrongStatus"):
        world.desk.fill_invoice_internal("0xmissing", 1_000 * USD, ref_out, NOW)
    assert world.desk.remaining_daily_usd(NOW) == 50_000 * USD  # rejected fills consume nothing

    assert world.desk.fill_invoice_internal(invoice_id, 1_000 * USD, floor, NOW) == floor
    assert world.desk.fill_invoice_internal(invoice_id, 1_000 * USD, ref_out, NOW) == ref_out
    assert world.registry.remaining_usd(invoice_id) == 1_000 * USD


# --------------------------------------------------------------------------- inventory rebalancing


def test_agent_rebalances_a_skewed_inventory_at_a_bounded_cost():
    world = make_world(desk_usd=150_000, desk_krw=70_000_000)  # KRW is 25% of NAV, target 50% +/- 10%
    assert world.agent.krw_share_bps() == 2_500

    entry = world.agent.tick(NOW + 1)
    assert entry["kind"] == "rebalance" and entry["side"] == "buy_krw"
    assert 0 < entry["cost_bps"] <= 60
    assert entry["trade_usd"] <= 10_000
    assert world.agent.krw_share_bps() > 2_500
    assert world.agent.rebalance_cost_usd > 0 and world.agent.rebalance_count == 1

    # The pool now sits ~60 bps from the reference rate: buying more would cost too much,
    # and selling the KRW straight back for the spread would undo the rebalance.
    again = world.agent.tick(NOW + 2)
    assert again["kind"] == "refuse" and again["action"] == "rebalance"
    assert world.agent.trade_count == 0

    # Once outside flow brings the pool back, the agent carries on.
    world.venue.reserve_usd, world.venue.reserve_krw = 1_000_000 * USD, 1_400_000_000 * KRW
    assert world.agent.tick(NOW + 3)["kind"] == "rebalance"
    assert world.agent.rebalance_count == 2


def test_spread_capture_takes_priority_when_it_also_fixes_the_skew():
    world = make_world(desk_usd=150_000, desk_krw=70_000_000)
    world.provider.set(1380)  # the pool sells KRW cheaply, and the desk needs KRW anyway
    entry = world.agent.tick(NOW + 1)
    assert entry["kind"] == "trade" and entry["side"] == "buy_krw"
    assert entry["profit_usd"] > 0


def test_balanced_inventory_is_left_alone():
    world = make_world()
    assert world.agent.tick(NOW + 1)["kind"] == "idle"
    assert world.agent.rebalance_count == 0
    assert world.agent.snapshot(NOW + 2)["krw_share_bps"] == 5_000


# --------------------------------------------------------------------------- simulator fidelity


def test_sim_desk_reproduces_the_contract_numbers():
    world = make_world()
    amount_in = 1_000 * USD
    floor = fxmath.guard_floor(1_400_000 * KRW, 100)
    assert floor == 1_386_000 * KRW

    expected = fxmath.cpmm_out(amount_in, 1_000_000 * USD, 1_400_000_000 * KRW)
    assert world.desk.swap(True, amount_in, floor, NOW) == expected
    assert world.desk.balances().usd == 99_000 * USD
    assert world.desk.balances().krw == 140_000_000 * KRW + expected
    assert world.desk.remaining_daily_usd(NOW) == 49_000 * USD


def test_sim_desk_rejects_what_the_contract_rejects():
    world = make_world()
    desk = world.desk
    floor = fxmath.guard_floor(1_400_000 * KRW, 100)

    with pytest.raises(DeskError, match="MinOutBelowGuard"):
        desk.swap(True, 1_000 * USD, floor - 1, NOW)
    with pytest.raises(DeskError, match="per-trade cap"):
        desk.swap(True, 10_001 * USD, 0, NOW)
    with pytest.raises(DeskError, match="stale"):
        desk.swap(True, 1_000 * USD, floor, NOW + 901)
    with pytest.raises(DeskError, match="RateJumpTooLarge"):
        desk.update_rate(to_rate_e18(1500), NOW)
    with pytest.raises(DeskError, match="ZeroAmount|zero-size"):
        desk.swap(True, 0, 0, NOW)

    # A swap the venue rejects must not consume any daily allowance (a revert is atomic).
    big_floor = fxmath.guard_floor(14_000_000 * KRW, 100)
    with pytest.raises(VenueError, match="InsufficientOutput"):
        desk.swap(True, 10_000 * USD, big_floor, NOW)
    assert desk.remaining_daily_usd(NOW) == 50_000 * USD
    assert desk.balances().usd == 100_000 * USD

    desk.pause()
    with pytest.raises(DeskError, match="halted"):
        desk.swap(True, 1_000 * USD, floor, NOW)
    desk.unpause()
    assert desk.swap(True, 1_000 * USD, floor, NOW) > floor


def test_sim_registry_follows_the_invoice_lifecycle_rules():
    registry = SimRegistry()
    invoice_id = registry.register_invoice("seller", "terms", 3_000 * USD, NOW + 60, 1, NOW)
    assert registry.status(invoice_id) == "open"

    with pytest.raises(DeskError, match="InvoiceExists"):
        registry.register_invoice("seller", "terms", 3_000 * USD, NOW + 60, 1, NOW)
    with pytest.raises(DeskError, match="InvalidAmount"):
        registry.register_invoice("seller", "terms", 0, NOW + 60, 2, NOW)
    with pytest.raises(DeskError, match="InvalidExpiry"):
        registry.register_invoice("seller", "terms", 1, NOW, 3, NOW)
    with pytest.raises(DeskError, match="WrongStatus"):
        registry.record_fill(invoice_id, 1, 1, NOW)

    other = registry.register_invoice("seller", "terms", 100 * USD, NOW + 60, 9, NOW)
    with pytest.raises(DeskError, match="InvoiceExpired"):
        registry.attest_payment(other, "late", "buyer", NOW + 60)
    with pytest.raises(DeskError, match="NotPayee"):
        registry.cancel(other, "stranger")
    registry.cancel(other, "seller")
    assert registry.status(other) == "cancelled"

    registry.attest_payment(invoice_id, "pay-1", "buyer", NOW + 1)
    third = registry.register_invoice("seller", "terms", 100 * USD, NOW + 60, 10, NOW)
    with pytest.raises(DeskError, match="PaymentRefUsed"):
        registry.attest_payment(third, "pay-1", "buyer", NOW + 1)

    with pytest.raises(DeskError, match="Overfill"):
        registry.record_fill(invoice_id, 3_001 * USD, 1, NOW + 2)
    registry.record_fill(invoice_id, 1_000 * USD, 1_390_000 * KRW, NOW + 2)
    assert registry.status(invoice_id) == "paid"
    registry.record_fill(invoice_id, 2_000 * USD, 2_780_000 * KRW, NOW + 3)
    assert registry.status(invoice_id) == "settled"
    assert registry.invoices[invoice_id].krw_delivered == 4_170_000 * KRW
    assert registry.remaining_usd(invoice_id) == 0
