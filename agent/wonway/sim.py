"""In-memory stand-ins for the pool, the registry and FxDesk.

They follow the contracts rule for rule (same formulas, same limits, same failure cases),
which lets the whole product run and be tested without a chain or a network connection.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from . import fxmath
from .fxmath import BPS
from .ports import Balances, DeskError, PoolState, TokenSpec, VenueError
from .risk import RiskEngine, RiskLimits


class SimVenue:
    """Constant-product pool, mirror of DemoPool.sol."""

    def __init__(self, reserve_usd: int, reserve_krw: int, fee_bps: int = 30) -> None:
        self.reserve_usd = reserve_usd
        self.reserve_krw = reserve_krw
        self.fee_bps = fee_bps

    def state(self) -> PoolState:
        return PoolState(self.reserve_usd, self.reserve_krw, self.fee_bps)

    def quote(self, usd_to_krw: bool, amount_in: int) -> int:
        if usd_to_krw:
            return fxmath.cpmm_out(amount_in, self.reserve_usd, self.reserve_krw, self.fee_bps)
        return fxmath.cpmm_out(amount_in, self.reserve_krw, self.reserve_usd, self.fee_bps)

    def swap(self, usd_to_krw: bool, amount_in: int, min_out: int) -> int:
        out = self.quote(usd_to_krw, amount_in)
        if out < min_out:
            raise VenueError(f"InsufficientOutput({out}, {min_out})")
        if usd_to_krw:
            self.reserve_usd += amount_in
            self.reserve_krw -= out
        else:
            self.reserve_krw += amount_in
            self.reserve_usd -= out
        return out


@dataclass
class SimInvoice:
    payee: str
    usd_amount: int
    expiry: float
    terms_hash: str
    status: str = "open"  # open | paid | settled | cancelled
    payer: str = ""
    payment_ref: str = ""
    usd_filled: int = 0
    krw_delivered: int = 0
    created_at: float = 0.0
    paid_at: float = 0.0
    settled_at: float = 0.0


class SimRegistry:
    """Mirror of SettlementRegistry.sol."""

    def __init__(self) -> None:
        self.invoices: dict[str, SimInvoice] = {}
        self._payment_refs: set[str] = set()

    @staticmethod
    def compute_invoice_id(payee: str, terms_hash: str, nonce: int) -> str:
        return "0x" + hashlib.sha256(f"{payee}|{terms_hash}|{nonce}".encode()).hexdigest()

    def register_invoice(self, payee: str, terms_hash: str, usd_amount: int, expiry: float, nonce: int, now: float) -> str:
        if usd_amount <= 0:
            raise DeskError("InvalidAmount")
        if expiry <= now:
            raise DeskError("InvalidExpiry")
        invoice_id = self.compute_invoice_id(payee, terms_hash, nonce)
        if invoice_id in self.invoices:
            raise DeskError("InvoiceExists")
        self.invoices[invoice_id] = SimInvoice(payee, usd_amount, expiry, terms_hash, created_at=now)
        return invoice_id

    def attest_payment(self, invoice_id: str, payment_ref: str, payer: str, now: float) -> None:
        inv = self._get(invoice_id)
        if inv.status != "open":
            raise DeskError(f"WrongStatus({inv.status})")
        if now >= inv.expiry:
            raise DeskError("InvoiceExpired")
        if not payment_ref:
            raise DeskError("InvalidPaymentRef")
        if payment_ref in self._payment_refs:
            raise DeskError("PaymentRefUsed")
        self._payment_refs.add(payment_ref)
        inv.payment_ref, inv.payer, inv.paid_at, inv.status = payment_ref, payer, now, "paid"

    def record_fill(self, invoice_id: str, usd_in: int, krw_out: int, now: float) -> None:
        inv = self._get(invoice_id)
        if inv.status != "paid":
            raise DeskError(f"WrongStatus({inv.status})")
        if usd_in <= 0:
            raise DeskError("InvalidAmount")
        remaining = inv.usd_amount - inv.usd_filled
        if usd_in > remaining:
            raise DeskError(f"Overfill({usd_in}, {remaining})")
        inv.usd_filled += usd_in
        inv.krw_delivered += krw_out
        if inv.usd_filled == inv.usd_amount:
            inv.status, inv.settled_at = "settled", now

    def cancel(self, invoice_id: str, caller: str) -> None:
        inv = self._get(invoice_id)
        if caller != inv.payee:
            raise DeskError("NotPayee")
        if inv.status != "open":
            raise DeskError(f"WrongStatus({inv.status})")
        inv.status = "cancelled"

    def status(self, invoice_id: str) -> str:
        inv = self.invoices.get(invoice_id)
        return inv.status if inv else "none"

    def remaining_usd(self, invoice_id: str) -> int:
        inv = self.invoices.get(invoice_id)
        return inv.usd_amount - inv.usd_filled if inv else 0

    def payee_of(self, invoice_id: str) -> str:
        return self._get(invoice_id).payee

    def get(self, invoice_id: str) -> SimInvoice | None:
        return self.invoices.get(invoice_id)

    def _get(self, invoice_id: str) -> SimInvoice:
        inv = self.invoices.get(invoice_id)
        if inv is None:
            raise DeskError("WrongStatus(none)")
        return inv


@dataclass
class SimDesk:
    """Mirror of FxDesk.sol: same limits, same order of checks."""

    venue: SimVenue
    registry: SimRegistry
    risk_limits: RiskLimits
    rate_e18: int
    now: float
    tokens: TokenSpec = field(default_factory=TokenSpec)
    usd: int = 0
    krw: int = 0
    max_rate_jump_bps: int = 500
    payouts: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.rate_updated_at = self.now
        self._risk = RiskEngine(self.risk_limits, peak_nav_usd=self.nav_usd())

    # ---------------------------------------------------------------- views

    def limits(self) -> RiskLimits:
        return self._risk.limits

    def balances(self) -> Balances:
        return Balances(self.usd, self.krw)

    def ref_rate(self) -> tuple[int, float]:
        return self.rate_e18, self.rate_updated_at

    def paused(self) -> bool:
        return self._risk.halted

    def peak_nav_usd(self) -> int:
        return self._risk.peak_nav_usd

    def remaining_daily_usd(self, now: float) -> int:
        return self._risk.remaining_daily_usd(now)

    def nav_usd(self) -> int:
        return self.usd + self._krw_to_usd(self.krw)

    # ---------------------------------------------------------------- owner actions

    def set_limits(self, **changes: int) -> RiskLimits:
        return self._risk.update_limits(**changes)

    def force_set_rate(self, rate_e18: int, now: float) -> None:
        if rate_e18 <= 0:
            raise DeskError("InvalidRate")
        self.rate_e18, self.rate_updated_at = rate_e18, now

    def pause(self) -> None:
        self._risk.halt("paused by operator")

    def unpause(self) -> None:
        self._risk.resume()

    def reset_peak(self) -> None:
        self._risk.peak_nav_usd = self.nav_usd()

    # ---------------------------------------------------------------- operator actions

    def update_rate(self, rate_e18: int, now: float) -> None:
        if rate_e18 <= 0:
            raise DeskError("InvalidRate")
        if abs(rate_e18 - self.rate_e18) * BPS > self.rate_e18 * self.max_rate_jump_bps:
            raise DeskError(f"RateJumpTooLarge({self.rate_e18}, {rate_e18})")
        self.rate_e18, self.rate_updated_at = rate_e18, now

    def swap(self, usd_to_krw: bool, amount_in: int, min_out: int, now: float) -> int:
        trade_usd = amount_in if usd_to_krw else self._krw_to_usd(amount_in)
        self._pre_trade(now, trade_usd)
        out = self._swap(usd_to_krw, amount_in, min_out)
        self._risk.record_trade(now, trade_usd)
        self._post_trade()
        return out

    def fill_invoice(self, invoice_id: str, usd_in: int, min_krw_out: int, now: float) -> int:
        # Validate the invoice first so a rejected fill leaves the simulator untouched,
        # just as a reverted transaction leaves the chain untouched.
        status = self.registry.status(invoice_id)
        if status != "paid":
            raise DeskError(f"WrongStatus({status})")
        remaining = self.registry.remaining_usd(invoice_id)
        if usd_in > remaining:
            raise DeskError(f"Overfill({usd_in}, {remaining})")

        self._pre_trade(now, usd_in)
        krw_out = self._swap(True, usd_in, min_krw_out)
        self._risk.record_trade(now, usd_in)
        self.registry.record_fill(invoice_id, usd_in, krw_out, now)
        payee = self.registry.payee_of(invoice_id)
        self.krw -= krw_out
        self.payouts[payee] = self.payouts.get(payee, 0) + krw_out
        self._risk.remove_capital(usd_in)
        self._post_trade()
        return krw_out

    def fill_invoice_internal(self, invoice_id: str, usd_in: int, krw_out: int, now: float) -> int:
        """Mirror of FxDesk.fillInvoiceInternal: pay the seller from desk inventory."""
        status = self.registry.status(invoice_id)
        if status != "paid":
            raise DeskError(f"WrongStatus({status})")
        remaining = self.registry.remaining_usd(invoice_id)
        if usd_in > remaining:
            raise DeskError(f"Overfill({usd_in}, {remaining})")

        self._pre_trade(now, usd_in)
        ref_out = self._usd_to_krw(usd_in)
        floor = fxmath.guard_floor(ref_out, self._risk.limits.max_deviation_bps)
        if krw_out < floor:
            raise DeskError(f"MinOutBelowGuard({krw_out}, {floor})")
        if krw_out > ref_out:
            raise DeskError(f"AboveReference({krw_out}, {ref_out})")
        if krw_out > self.krw:
            raise DeskError("ERC20InsufficientBalance")

        self._risk.record_trade(now, usd_in)
        self.registry.record_fill(invoice_id, usd_in, krw_out, now)
        payee = self.registry.payee_of(invoice_id)
        self.krw -= krw_out
        self.payouts[payee] = self.payouts.get(payee, 0) + krw_out
        self._risk.remove_capital(usd_in)
        self._post_trade()
        return krw_out

    # ---------------------------------------------------------------- internals

    def _usd_to_krw(self, usd_amount: int) -> int:
        return fxmath.usd_to_krw_at_ref(usd_amount, self.rate_e18, self.tokens.usd_decimals, self.tokens.krw_decimals)

    def _krw_to_usd(self, krw_amount: int) -> int:
        return fxmath.krw_to_usd_at_ref(krw_amount, self.rate_e18, self.tokens.usd_decimals, self.tokens.krw_decimals)

    def _pre_trade(self, now: float, trade_usd: int) -> None:
        # Volume is recorded only after the swap succeeds: a reverted transaction
        # consumes no daily allowance on-chain either.
        decision = self._risk.check_trade(now, trade_usd, now - self.rate_updated_at)
        if not decision:
            raise DeskError(decision.reason)

    def _swap(self, usd_to_krw: bool, amount_in: int, min_out: int) -> int:
        if amount_in <= 0:
            raise DeskError("ZeroAmount")
        balance_in = self.usd if usd_to_krw else self.krw
        if amount_in > balance_in:
            raise DeskError("ERC20InsufficientBalance")
        ref_out = self._usd_to_krw(amount_in) if usd_to_krw else self._krw_to_usd(amount_in)
        floor = fxmath.guard_floor(ref_out, self._risk.limits.max_deviation_bps)
        if min_out < floor:
            raise DeskError(f"MinOutBelowGuard({min_out}, {floor})")
        out = self.venue.swap(usd_to_krw, amount_in, min_out)
        if usd_to_krw:
            self.usd -= amount_in
            self.krw += out
        else:
            self.krw -= amount_in
            self.usd += out
        return out

    def _post_trade(self) -> None:
        self._risk.mark_nav(self.nav_usd())
