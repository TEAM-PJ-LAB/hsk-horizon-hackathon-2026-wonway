import pytest

from wonway import fxmath
from wonway.fxmath import RATE_UNIT

USD = 10**6
KRW = 10**18
POOL_USD = 1_000_000 * USD
POOL_KRW = 1_400_000_000 * KRW


def rate(value: float) -> int:
    return fxmath.to_rate_e18(value)


def test_reference_conversions_match_the_contract():
    assert fxmath.usd_to_krw_at_ref(1 * USD, rate(1400), 6, 18) == 1400 * KRW
    assert fxmath.krw_to_usd_at_ref(1400 * KRW, rate(1400), 6, 18) == 1 * USD
    assert fxmath.usd_to_krw_at_ref(2_500 * USD, rate(1400), 6, 18) == 3_500_000 * KRW
    assert fxmath.from_rate_e18(rate(1391.25)) == 1391.25
    assert rate(1400) == 1400 * RATE_UNIT


def test_cpmm_out_uses_the_demo_pool_formula():
    amount_in = 1_000 * USD
    in_with_fee = amount_in * 9970
    expected = in_with_fee * POOL_KRW // (POOL_USD * 10_000 + in_with_fee)
    out = fxmath.cpmm_out(amount_in, POOL_USD, POOL_KRW)
    assert out == expected
    # 1,000 USD buys about 1,394,409.77 KRW in this pool (0.30% fee + ~0.10% impact).
    assert 1_394_409 * KRW < out < 1_394_410 * KRW


@pytest.mark.parametrize("args", [(0, 1, 1), (-5, 1, 1), (1, 0, 1), (1, 1, 0)])
def test_cpmm_out_rejects_bad_inputs(args):
    with pytest.raises(ValueError):
        fxmath.cpmm_out(*args)


def test_pool_rate_and_deviation():
    assert fxmath.pool_rate_e18(POOL_USD, POOL_KRW, 6, 18) == rate(1400)
    assert fxmath.deviation_bps(rate(1414), rate(1400)) == pytest.approx(100.0)
    assert fxmath.deviation_bps(rate(1386), rate(1400)) == pytest.approx(-100.0)
    with pytest.raises(ValueError):
        fxmath.pool_rate_e18(0, POOL_KRW, 6, 18)


def test_guard_floor_matches_the_contract_example():
    assert fxmath.guard_floor(1_400_000 * KRW, 100) == 1_386_000 * KRW
    assert fxmath.guard_floor(1_000 * USD, 0) == 1_000 * USD


def test_no_arbitrage_inside_the_fee_band():
    assert fxmath.optimal_arb(POOL_USD, POOL_KRW, rate(1400), 6, 18) is None
    # 0.14% gap is smaller than the 0.30% fee
    assert fxmath.optimal_arb(POOL_USD, POOL_KRW, rate(1398), 6, 18) is None
    assert fxmath.optimal_arb(POOL_USD, POOL_KRW, rate(1402), 6, 18) is None


def _profit(usd_to_krw: bool, amount_in: int, ref: int) -> int:
    if usd_to_krw:
        out = fxmath.cpmm_out(amount_in, POOL_USD, POOL_KRW)
    else:
        out = fxmath.cpmm_out(amount_in, POOL_KRW, POOL_USD)
    return fxmath.trade_profit_usd(usd_to_krw, amount_in, out, ref, 6, 18)


@pytest.mark.parametrize("ref_rate,expect_buy_krw", [(1380, True), (1350, True), (1420, False), (1460, False)])
def test_optimal_arb_direction_and_optimality(ref_rate, expect_buy_krw):
    ref = rate(ref_rate)
    plan = fxmath.optimal_arb(POOL_USD, POOL_KRW, ref, 6, 18)
    assert plan is not None
    assert plan.usd_to_krw is expect_buy_krw
    assert plan.usd_value > 0

    best = _profit(plan.usd_to_krw, plan.amount_in, ref)
    assert best > 0
    # The closed-form size beats trading 10% less or 10% more.
    assert best >= _profit(plan.usd_to_krw, plan.amount_in * 9 // 10, ref)
    assert best >= _profit(plan.usd_to_krw, plan.amount_in * 11 // 10, ref)


def test_trade_profit_sign():
    ref = rate(1400)
    # Paying 1,000 USD for 1,414,000 KRW is a 10 USD gain at 1,400 KRW/USD.
    assert fxmath.trade_profit_usd(True, 1_000 * USD, 1_414_000 * KRW, ref, 6, 18) == 10 * USD
    # Selling 1,400,000 KRW for 990 USD is a 10 USD loss.
    assert fxmath.trade_profit_usd(False, 1_400_000 * KRW, 990 * USD, ref, 6, 18) == -10 * USD


def test_twap_slices():
    assert fxmath.twap_slices(10, 3) == [3, 3, 2, 2]
    assert fxmath.twap_slices(5, 5) == [5]
    assert fxmath.twap_slices(0, 5) == []
    slices = fxmath.twap_slices(20_000 * USD, 6_000 * USD)
    assert sum(slices) == 20_000 * USD
    assert len(slices) == 4
    assert max(slices) <= 6_000 * USD
    assert max(slices) - min(slices) <= 1
    with pytest.raises(ValueError):
        fxmath.twap_slices(10, 0)


def _v3_exact_in_token0(sqrt_price_x96: int, liquidity: int, amount_in: int) -> int:
    """Uniswap V3 SwapMath inside one range, no fee: token0 in, token1 out (rounded down)."""
    q96 = fxmath.Q96
    next_sqrt = (liquidity * q96 * sqrt_price_x96 + liquidity * q96 + amount_in * sqrt_price_x96 - 1) // (
        liquidity * q96 + amount_in * sqrt_price_x96
    )  # rounded up, as getNextSqrtPriceFromAmount0RoundingUp
    return liquidity * (sqrt_price_x96 - next_sqrt) // q96


def test_v3_virtual_reserves_trade_like_the_v3_pool():
    # A tKRW(token0)/tUSD(token1) pool at 1,400 KRW per USD with real HSKSwap-sized liquidity.
    sqrt_price_x96 = 2117461710800167449905  # isqrt((1e6 << 192) // (1400 * 1e18))
    liquidity = 37_000_000_000_000_000_000  # about 1M USD of virtual depth
    x0, y1 = fxmath.v3_virtual_reserves(sqrt_price_x96, liquidity)
    rate = fxmath.pool_rate_e18(y1, x0, 6, 18) / 1e18
    assert rate == pytest.approx(1400, rel=1e-9)
    for krw_in in (10**18, 1_000_000 * 10**18, 50_000_000 * 10**18):
        exact = _v3_exact_in_token0(sqrt_price_x96, liquidity, krw_in)
        assert fxmath.cpmm_out(krw_in, x0, y1, fee_bps=0) == pytest.approx(exact, abs=2)


def test_v3_virtual_reserves_reject_an_uninitialized_pool():
    with pytest.raises(ValueError):
        fxmath.v3_virtual_reserves(0, 10**18)
