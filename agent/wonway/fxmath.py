"""Pure FX and AMM math shared by the agent, the simulator and the tests.

Token amounts are integers in token units (USD stable: 6 decimals, KRW: 18 decimals).
The reference rate is KRW per 1 USD as a 1e18 fixed-point integer, exactly as in FxDesk.sol,
so every number computed here matches what the contracts compute on-chain.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, getcontext

getcontext().prec = 60

BPS = 10_000
RATE_UNIT = 10**18


def to_rate_e18(krw_per_usd: float | str | Decimal) -> int:
    """1400.5 -> 1400.5e18 as an integer."""
    return int(Decimal(str(krw_per_usd)) * RATE_UNIT)


def from_rate_e18(rate_e18: int) -> float:
    return float(Decimal(rate_e18) / RATE_UNIT)


def usd_to_krw_at_ref(usd_amount: int, rate_e18: int, usd_decimals: int, krw_decimals: int) -> int:
    return usd_amount * rate_e18 * 10**krw_decimals // (RATE_UNIT * 10**usd_decimals)


def krw_to_usd_at_ref(krw_amount: int, rate_e18: int, usd_decimals: int, krw_decimals: int) -> int:
    return krw_amount * RATE_UNIT * 10**usd_decimals // (rate_e18 * 10**krw_decimals)


def cpmm_out(amount_in: int, reserve_in: int, reserve_out: int, fee_bps: int = 30) -> int:
    """Constant-product output, identical to DemoPool.getAmountOut."""
    if amount_in <= 0:
        raise ValueError("amount_in must be positive")
    if reserve_in <= 0 or reserve_out <= 0:
        raise ValueError("pool has no liquidity")
    in_with_fee = amount_in * (BPS - fee_bps)
    return in_with_fee * reserve_out // (reserve_in * BPS + in_with_fee)


Q96 = 2**96


def v3_virtual_reserves(sqrt_price_x96: int, liquidity: int) -> tuple[int, int]:
    """Virtual reserves (token0, token1) of a Uniswap V3 pool at its current price.

    Inside the active liquidity range a V3 pool trades exactly like a constant-product pool
    with these reserves (x * y = L^2, sqrt(y / x) = sqrtPrice), so the agent's constant-product
    sizing applies to HSKSwap unchanged as long as a trade stays inside the range.
    """
    if sqrt_price_x96 <= 0:
        raise ValueError("pool is not initialized")
    return liquidity * Q96 // sqrt_price_x96, liquidity * sqrt_price_x96 // Q96


def pool_rate_e18(reserve_usd: int, reserve_krw: int, usd_decimals: int, krw_decimals: int) -> int:
    """Pool mid price as KRW per USD (1e18 fixed point)."""
    if reserve_usd <= 0:
        raise ValueError("pool has no USD liquidity")
    return reserve_krw * RATE_UNIT * 10**usd_decimals // (reserve_usd * 10**krw_decimals)


def deviation_bps(pool_rate: int, ref_rate: int) -> float:
    """Signed gap between the pool and the reference rate, in basis points.

    Positive: the pool pays more KRW per USD than the reference (KRW is cheap in the pool).
    """
    return float(Decimal(pool_rate - ref_rate) * BPS / Decimal(ref_rate))


def guard_floor(ref_out: int, max_deviation_bps: int) -> int:
    """Lowest minOut FxDesk accepts for a trade whose reference output is `ref_out`."""
    return ref_out * (BPS - max_deviation_bps) // BPS


@dataclass(frozen=True)
class ArbPlan:
    usd_to_krw: bool
    amount_in: int  # token units of the input token
    usd_value: int  # USD token units, input valued at the reference rate


def optimal_arb(
    reserve_usd: int,
    reserve_krw: int,
    ref_rate_e18: int,
    usd_decimals: int,
    krw_decimals: int,
    fee_bps: int = 30,
) -> ArbPlan | None:
    """Profit-maximising trade against a constant-product pool, valuing KRW at the reference rate.

    For a USD->KRW trade the marginal output equals the reference rate when
    x + g*dx = sqrt(g*x*y/r), with g = 1 - fee. The KRW->USD case is symmetric.
    Returns None when the pool is inside the no-arbitrage band created by the fee.
    """
    x = Decimal(reserve_usd) / 10**usd_decimals
    y = Decimal(reserve_krw) / 10**krw_decimals
    r = Decimal(ref_rate_e18) / RATE_UNIT
    g = Decimal(BPS - fee_bps) / BPS
    if x <= 0 or y <= 0 or r <= 0:
        return None

    if g * y / x > r:  # pool pays more KRW per USD than the reference: buy KRW
        dx = ((g * x * y / r).sqrt() - x) / g
        amount_in = int(dx * 10**usd_decimals)
        if amount_in <= 0:
            return None
        return ArbPlan(True, amount_in, amount_in)

    if g * x * r > y:  # pool pays more USD per KRW than the reference: sell KRW
        dy = ((g * x * y * r).sqrt() - y) / g
        amount_in = int(dy * 10**krw_decimals)
        if amount_in <= 0:
            return None
        return ArbPlan(False, amount_in, krw_to_usd_at_ref(amount_in, ref_rate_e18, usd_decimals, krw_decimals))

    return None


def trade_profit_usd(
    usd_to_krw: bool,
    amount_in: int,
    amount_out: int,
    ref_rate_e18: int,
    usd_decimals: int,
    krw_decimals: int,
) -> int:
    """Profit of a trade in USD token units, marking both legs at the reference rate."""
    if usd_to_krw:
        return krw_to_usd_at_ref(amount_out, ref_rate_e18, usd_decimals, krw_decimals) - amount_in
    return amount_out - krw_to_usd_at_ref(amount_in, ref_rate_e18, usd_decimals, krw_decimals)


def twap_slices(total: int, max_slice: int) -> list[int]:
    """Split `total` into the fewest near-equal slices that are each <= max_slice."""
    if total <= 0:
        return []
    if max_slice <= 0:
        raise ValueError("max_slice must be positive")
    count = -(-total // max_slice)
    base, extra = divmod(total, count)
    return [base + 1 if i < extra else base for i in range(count)]
