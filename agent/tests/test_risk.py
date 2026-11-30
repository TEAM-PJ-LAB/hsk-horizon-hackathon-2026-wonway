import pytest

from wonway.risk import DAY_SECONDS, RiskEngine, RiskLimits

USD = 10**6
NOW = 1_800_000_000.0  # any fixed timestamp


def limits(**overrides) -> RiskLimits:
    base = dict(per_trade_cap_usd=10_000 * USD, daily_cap_usd=30_000 * USD)
    base.update(overrides)
    return RiskLimits(**base)


@pytest.mark.parametrize(
    "bad",
    [
        dict(per_trade_cap_usd=0),
        dict(daily_cap_usd=1),
        dict(max_deviation_bps=1_001),
        dict(max_drawdown_bps=0),
        dict(max_drawdown_bps=5_001),
        dict(max_rate_age_s=0),
        dict(max_rate_age_s=DAY_SECONDS + 1),
    ],
)
def test_invalid_limits_are_rejected(bad):
    with pytest.raises(ValueError):
        RiskEngine(limits(**bad))


def test_check_trade_applies_every_rule():
    engine = RiskEngine(limits())
    assert engine.check_trade(NOW, 1_000 * USD, rate_age_s=10)
    assert engine.check_trade(NOW, 10_000 * USD, rate_age_s=900)

    assert engine.check_trade(NOW, 10_001 * USD, 10).reason == "per-trade cap exceeded"
    assert engine.check_trade(NOW, 0, 10).reason == "zero-size trade"
    assert "stale" in engine.check_trade(NOW, 1_000 * USD, 901).reason

    engine.halt("manual stop")
    decision = engine.check_trade(NOW, 1_000 * USD, 10)
    assert not decision and "manual stop" in decision.reason
    engine.resume()
    assert engine.check_trade(NOW, 1_000 * USD, 10)


def test_daily_cap_accumulates_and_resets_at_the_utc_day_boundary():
    engine = RiskEngine(limits())
    for _ in range(3):
        assert engine.check_trade(NOW, 10_000 * USD, 10)
        engine.record_trade(NOW, 10_000 * USD)
    assert engine.remaining_daily_usd(NOW) == 0
    assert engine.check_trade(NOW, 1 * USD, 10).reason == "daily cap exceeded"

    tomorrow = NOW + DAY_SECONDS
    assert engine.remaining_daily_usd(tomorrow) == 30_000 * USD
    assert engine.check_trade(tomorrow, 10_000 * USD, 10)
    engine.record_trade(tomorrow, 10_000 * USD)
    assert engine.remaining_daily_usd(tomorrow) == 20_000 * USD


def test_drawdown_breaker():
    engine = RiskEngine(limits(max_drawdown_bps=200), peak_nav_usd=200_000 * USD)
    assert engine.mark_nav(201_000 * USD) is False
    assert engine.peak_nav_usd == 201_000 * USD

    # Exactly 2% below the peak does not trip; one unit lower does.
    boundary = 201_000 * USD * 9_800 // 10_000
    assert engine.mark_nav(boundary) is False
    assert not engine.halted
    assert engine.mark_nav(boundary - 1) is True
    assert engine.halted and engine.halt_reason == "drawdown breaker"

    engine.resume(nav_usd=boundary - 1)
    assert not engine.halted
    assert engine.peak_nav_usd == boundary - 1


def test_capital_moves_shift_the_baseline_without_counting_as_losses():
    engine = RiskEngine(limits(), peak_nav_usd=100_000 * USD)
    engine.add_capital(5_000 * USD)
    assert engine.peak_nav_usd == 105_000 * USD
    engine.remove_capital(20_000 * USD)
    assert engine.peak_nav_usd == 85_000 * USD
    assert engine.mark_nav(85_000 * USD) is False
    engine.remove_capital(10**12)
    assert engine.peak_nav_usd == 0


def test_update_limits_validates_the_result():
    engine = RiskEngine(limits())
    engine.update_limits(per_trade_cap_usd=5_000 * USD)
    assert engine.limits.per_trade_cap_usd == 5_000 * USD
    with pytest.raises(ValueError):
        engine.update_limits(daily_cap_usd=1_000 * USD)
    assert engine.limits.daily_cap_usd == 30_000 * USD
