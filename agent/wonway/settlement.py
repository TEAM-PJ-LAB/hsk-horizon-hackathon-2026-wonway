"""Agent-to-agent invoice settlement.

    seller agent ── payment terms ──► buyer agent
         │ registerInvoice                 │ review terms against the on-chain record
         ▼                                 ▼
    SettlementRegistry            HSP Payment Mandate ─► HSP gateway (USD stablecoin)
         ▲                                 │
         └──── attestPayment ◄── orchestrator ──► FX agent converts and pays KRW

The buyer never trusts the document it was sent: it recomputes the terms hash and compares
payee, amount and expiry with what the seller registered on-chain, so terms that were altered
between quote and payment are caught before any money moves.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Protocol

from .agent import ConversionReport, FxAgent
from .fxmath import BPS
from .journal import Journal

X402_METHOD = "https://www.x402.org/"


def sha256_hex(text: str) -> str:
    return "0x" + hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class PaymentTerms:
    """What the seller agent asks to be paid. Hashed and anchored on-chain."""

    invoice_no: str
    seller_name: str
    payee: str  # seller wallet that receives KRW
    pay_to: str  # address that receives the USD stablecoin through HSP
    usd_amount: int  # USD token units
    expiry: float  # unix seconds
    nonce: int
    description: str = ""
    currency: str = "USD"
    settle_currency: str = "KRW"

    def canonical(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    def terms_hash(self) -> str:
        return sha256_hex(self.canonical())


class InvoiceBook(Protocol):
    """The parts of SettlementRegistry the settlement flow needs."""

    def register_invoice(
        self, payee: str, terms_hash: str, usd_amount: int, expiry: float, nonce: int, now: float
    ) -> str: ...

    def attest_payment(self, invoice_id: str, payment_ref: str, payer: str, now: float) -> None: ...

    def status(self, invoice_id: str) -> str: ...

    def get(self, invoice_id: str) -> Any: ...


class HspError(RuntimeError):
    pass


class HspClient(Protocol):
    """HSP Agentic Payment, reduced to what the buyer agent needs."""

    def get_chain_config(self) -> dict[str, Any]: ...

    def create_order(self, merchant_name: str, pay_to: str, cart_mandate: dict[str, Any]) -> dict[str, Any]: ...

    def pay(self, order: dict[str, Any], payer: str) -> dict[str, Any]: ...

    def query_payment(self, payment_id: str) -> dict[str, Any]: ...


# --------------------------------------------------------------------------- seller


class SellerAgent:
    def __init__(self, name: str, payee: str, pay_to: str, book: InvoiceBook) -> None:
        self.name = name
        self.payee = payee
        self.pay_to = pay_to
        self.book = book
        self._nonce = 0

    def issue_terms(
        self, invoice_no: str, usd_amount: int, now: float, ttl_s: float = 3_600, description: str = ""
    ) -> tuple[PaymentTerms, str]:
        """Create payment terms and anchor their hash on-chain. Returns (terms, invoice_id)."""
        self._nonce += 1
        terms = PaymentTerms(
            invoice_no=invoice_no,
            seller_name=self.name,
            payee=self.payee,
            pay_to=self.pay_to,
            usd_amount=usd_amount,
            expiry=now + ttl_s,
            nonce=self._nonce,
            description=description,
        )
        invoice_id = self.book.register_invoice(
            self.payee, terms.terms_hash(), usd_amount, terms.expiry, terms.nonce, now
        )
        return terms, invoice_id


# --------------------------------------------------------------------------- buyer


@dataclass
class BuyerPolicy:
    max_payment_usd: int  # USD token units
    allowed_payees: frozenset[str] = frozenset()  # empty = any payee


class BuyerAgent:
    def __init__(self, name: str, wallet: str, policy: BuyerPolicy) -> None:
        self.name = name
        self.wallet = wallet
        self.policy = policy

    def review(self, terms: PaymentTerms, invoice_id: str, book: InvoiceBook, now: float) -> list[str]:
        """Return every reason not to pay. An empty list means the terms are acceptable."""
        problems: list[str] = []
        record = book.get(invoice_id)
        if record is None:
            return ["invoice is not registered on-chain"]

        if book.status(invoice_id) != "open":
            problems.append(f"invoice is {book.status(invoice_id)}, not open")
        if record.terms_hash != terms.terms_hash():
            problems.append("terms do not match the hash registered on-chain")
        if record.payee != terms.payee:
            problems.append("payee differs from the on-chain record")
        if record.usd_amount != terms.usd_amount:
            problems.append("amount differs from the on-chain record")
        if now >= terms.expiry or now >= record.expiry:
            problems.append("terms have expired")
        if terms.currency != "USD":
            problems.append(f"unsupported currency {terms.currency}")
        if terms.usd_amount > self.policy.max_payment_usd:
            problems.append("amount exceeds the buyer's payment limit")
        if self.policy.allowed_payees and terms.payee not in self.policy.allowed_payees:
            problems.append("payee is not on the buyer's allowlist")
        return problems

    def build_cart_mandate(
        self, terms: PaymentTerms, chain_config: dict[str, Any], usd_decimals: int = 6
    ) -> dict[str, Any]:
        """Turn accepted terms into an HSP Cart Mandate.

        Network and token values are copied from HSP's own `get_chain_config` response and
        never chosen from memory. `merchant_authorization` is deliberately absent: HSP adds it.
        The layout follows the Cart Mandate fields named in the HSP guide (`contents.id`,
        `cart_expiry`, `payment_request.method_data[]`, `payment_request.details`); it has to be
        checked against the live `create_order` schema before the first QA payment.
        """
        amount = terms.usd_amount / 10**usd_decimals
        expiry = datetime.fromtimestamp(terms.expiry, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {
            "contents": {
                "id": terms.terms_hash(),
                "cart_expiry": expiry,
                "payment_request": {
                    "method_data": [
                        {
                            "supported_methods": [X402_METHOD],
                            "data": {"x402Version": 2, **_payment_target(chain_config)},
                        }
                    ],
                    "details": {
                        "id": terms.invoice_no,
                        "display_items": [
                            {
                                "label": terms.description or terms.invoice_no,
                                "amount": {"currency": "USD", "value": f"{amount:.2f}"},
                            }
                        ],
                        "total": {"label": "Total", "amount": {"currency": "USD", "value": f"{amount:.2f}"}},
                    },
                },
            }
        }


def _payment_target(chain_config: dict[str, Any]) -> dict[str, Any]:
    """Pick the network/token pair to pay with from HSP's chain configuration."""
    networks = chain_config.get("networks") or [chain_config]
    for network in networks:
        for token in network.get("tokens", []):
            return {
                "network": network.get("network"),
                "chain_id": network.get("chain_id"),
                "contract_address": token.get("address"),
                "coin": token.get("symbol") or token.get("coin"),
            }
    raise HspError("HSP chain configuration lists no payable token")


# --------------------------------------------------------------------------- HSP adapters


class MockHsp:
    """Local stand-in for the HSP gateway: orders, balances and one-time payments.

    IDs carry a random per-instance prefix, like the real gateway's globally unique IDs, so a
    restarted agent never reuses a payment reference that the registry has already consumed.
    """

    def __init__(self, balances: dict[str, int] | None = None, usd_decimals: int = 6) -> None:
        self.balances = dict(balances or {})
        self.usd_decimals = usd_decimals
        self._session = secrets.token_hex(4)
        self.orders: dict[str, dict[str, Any]] = {}
        self.payments: dict[str, dict[str, Any]] = {}

    def get_chain_config(self) -> dict[str, Any]:
        return {
            "networks": [
                {
                    "network": "mock-testnet",
                    "chain_id": 0,
                    "tokens": [
                        {
                            "symbol": "USDC",
                            "address": "0x" + "00" * 19 + "01",
                            "decimals": self.usd_decimals,
                            "payment_protocol": "eip3009",
                        }
                    ],
                }
            ]
        }

    def create_order(self, merchant_name: str, pay_to: str, cart_mandate: dict[str, Any]) -> dict[str, Any]:
        contents = cart_mandate["contents"]
        total = contents["payment_request"]["details"]["total"]["amount"]
        if total["currency"] != "USD":
            raise HspError("amount.currency must be USD")
        if "merchant_authorization" in cart_mandate:
            raise HspError("merchant_authorization must not be provided")
        order_id = f"order-{self._session}-{len(self.orders) + 1}"
        order = {
            "order_id": order_id,
            "merchant_name": merchant_name,
            "pay_to": pay_to,
            "cart_id": contents["id"],
            "amount_raw": round(float(total["value"]) * 10**self.usd_decimals),
            "status": "created",
        }
        self.orders[order_id] = order
        return dict(order)

    def pay(self, order: dict[str, Any], payer: str) -> dict[str, Any]:
        stored = self.orders.get(order.get("order_id", ""))
        if stored is None:
            raise HspError("unknown order")
        if stored["status"] == "paid":
            raise HspError("order is already paid")
        payment_id = f"payment-{self._session}-{len(self.payments) + 1}"
        amount = stored["amount_raw"]
        if self.balances.get(payer, 0) < amount:
            payment = {"payment_id": payment_id, "order_id": stored["order_id"], "status": "failed",
                       "reason": "insufficient balance"}
        else:
            self.balances[payer] -= amount
            self.balances[stored["pay_to"]] = self.balances.get(stored["pay_to"], 0) + amount
            stored["status"] = "paid"
            payment = {"payment_id": payment_id, "order_id": stored["order_id"], "status": "success",
                       "payer": payer, "amount_raw": amount,
                       "tx_hash": sha256_hex(payment_id + stored["cart_id"])}
        self.payments[payment_id] = payment
        return dict(payment)

    def query_payment(self, payment_id: str) -> dict[str, Any]:
        payment = self.payments.get(payment_id)
        if payment is None:
            raise HspError("unknown payment")
        return dict(payment)


HSP_QA_URL = "https://mcp-qa.hashkeymerchant.com/"
HSP_TOOLS = (
    "get_chain_config",
    "create_order",
    "get_order",
    "prepare_payment",
    "finalize_payment",
    "estimate_fee",
    "submit_payment",
    "query_payment",
)


class HspMcpClient:
    """HSP Agentic Payment over MCP (QA environment).

    `call` is a function `(tool_name, arguments) -> result`; `wonway.hsp_mcp.connect()` builds
    one on top of the MCP SDK. Access requires the caller's public IP to be on HSP's QA
    allowlist.

    Status: `get_chain_config`, `create_order`, `get_order` and `query_payment` follow the
    published guide. The signing leg (`prepare_payment` -> wallet signature -> `finalize_payment`
    -> `submit_payment`) depends on the live tool schemas, which can only be read once the
    allowlist is in place, so `pay` refuses to guess and asks for them to be captured first
    with `wonway hsp-probe`.
    """

    def __init__(self, call: Callable[[str, dict[str, Any]], Any], tool_names: list[str] | None = None) -> None:
        self._call = call
        if tool_names is not None:
            missing = [name for name in HSP_TOOLS if name not in tool_names]
            if missing:
                raise HspError(f"HSP server is missing required tools: {', '.join(missing)}")

    def get_chain_config(self) -> dict[str, Any]:
        return _as_dict(self._call("get_chain_config", {}))

    def create_order(self, merchant_name: str, pay_to: str, cart_mandate: dict[str, Any]) -> dict[str, Any]:
        return _as_dict(
            self._call("create_order", {"merchant_name": merchant_name, "pay_to": pay_to, "cart_mandate": cart_mandate})
        )

    def get_order(self, arguments: dict[str, Any]) -> dict[str, Any]:
        return _as_dict(self._call("get_order", arguments))

    def pay(self, order: dict[str, Any], payer: str) -> dict[str, Any]:
        raise HspError(
            "live HSP signing flow is not wired yet: capture the tool schemas with `wonway hsp-probe` "
            "after the IP allowlist is confirmed"
        )

    def query_payment(self, payment_id: str) -> dict[str, Any]:
        return _as_dict(self._call("query_payment", {"payment_id": payment_id}))


def _as_dict(result: Any) -> dict[str, Any]:
    if isinstance(result, dict):
        return result
    if isinstance(result, str):
        try:
            parsed = json.loads(result)
        except json.JSONDecodeError as exc:
            raise HspError(f"HSP returned non-JSON text: {result[:120]}") from exc
        if isinstance(parsed, dict):
            return parsed
    raise HspError(f"unexpected HSP response type: {type(result).__name__}")


# --------------------------------------------------------------------------- orchestration


@dataclass
class SettlementReceipt:
    invoice_id: str
    invoice_no: str
    status: str  # settled | partially_settled | rejected | payment_failed
    usd_amount: float = 0.0
    krw_delivered: float = 0.0
    effective_rate: float = 0.0
    cost_bps: float = 0.0
    elapsed_s: float = 0.0
    payment_id: str = ""
    payment_ref: str = ""
    problems: list[str] = field(default_factory=list)
    timeline: list[tuple[str, float]] = field(default_factory=list)
    conversion: ConversionReport | None = None
    txs: list[dict] = field(default_factory=list)  # chain mode: the transactions this settlement sent


class SettlementOrchestrator:
    """Runs one invoice from accepted terms to KRW in the seller's wallet, and times it."""

    def __init__(
        self,
        book: InvoiceBook,
        hsp: HspClient,
        fx_agent: FxAgent,
        clock: Callable[[], float],
        merchant_name: str = "Team PJ",
        journal: Journal | None = None,
    ) -> None:
        self.book = book
        self.hsp = hsp
        self.fx_agent = fx_agent
        self.clock = clock
        self.merchant_name = merchant_name
        self.journal = journal or fx_agent.journal

    def settle(self, terms: PaymentTerms, invoice_id: str, buyer: BuyerAgent) -> SettlementReceipt:
        tokens = self.fx_agent.desk.tokens
        started = self.clock()
        receipt = SettlementReceipt(invoice_id, terms.invoice_no, "rejected", usd_amount=terms.usd_amount / tokens.usd_unit)
        mark = lambda step: receipt.timeline.append((step, round(self.clock() - started, 3)))  # noqa: E731

        # 1. The buyer agent checks the terms against the on-chain record and its own policy.
        receipt.problems = buyer.review(terms, invoice_id, self.book, self.clock())
        mark("terms_reviewed")
        if receipt.problems:
            self.journal.record(self.clock(), "settlement", invoice=invoice_id, status="rejected", problems=receipt.problems)
            return self._finish(receipt, started)

        # 2. Payment Mandate -> HSP order -> signed payment through the gateway.
        try:
            mandate = buyer.build_cart_mandate(terms, self.hsp.get_chain_config(), tokens.usd_decimals)
            order = self.hsp.create_order(self.merchant_name, terms.pay_to, mandate)
            mark("order_created")
            payment = self.hsp.pay(order, buyer.wallet)
            payment = self.hsp.query_payment(payment["payment_id"])
        except (HspError, KeyError) as exc:
            receipt.status, receipt.problems = "payment_failed", [str(exc)]
            self.journal.record(self.clock(), "settlement", invoice=invoice_id, status="payment_failed", reason=str(exc))
            return self._finish(receipt, started)
        mark("payment_settled")
        receipt.payment_id = payment["payment_id"]
        if payment.get("status") != "success":
            receipt.status = "payment_failed"
            receipt.problems = [payment.get("reason", f"payment status {payment.get('status')}")]
            self.journal.record(self.clock(), "settlement", invoice=invoice_id, status="payment_failed",
                                reason=receipt.problems[0])
            return self._finish(receipt, started)

        # 3. Anchor the verified payment on-chain. One payment can settle one invoice.
        receipt.payment_ref = sha256_hex(f"hsp:{payment['payment_id']}")
        self.book.attest_payment(invoice_id, receipt.payment_ref, buyer.wallet, self.clock())
        mark("payment_attested")

        # 4. The FX agent delivers KRW to the seller.
        conversion = self.fx_agent.convert_invoice(invoice_id, self.clock())
        mark("krw_delivered")
        receipt.conversion = conversion
        receipt.krw_delivered = conversion.krw_delivered / tokens.krw_unit
        if conversion.usd_filled:
            filled_usd = conversion.usd_filled / tokens.usd_unit
            receipt.effective_rate = round(receipt.krw_delivered / filled_usd, 4)
            ref_krw = self.fx_agent._usd_to_krw(conversion.usd_filled, self.fx_agent.desk.ref_rate()[0])
            receipt.cost_bps = round((ref_krw - conversion.krw_delivered) * BPS / ref_krw, 2)
        receipt.status = "settled" if conversion.complete else "partially_settled"
        if not conversion.complete:
            receipt.problems = [conversion.stopped_reason]
        self.journal.record(self.clock(), "settlement", invoice=invoice_id, status=receipt.status,
                            krw_delivered=receipt.krw_delivered, effective_rate=receipt.effective_rate)
        return self._finish(receipt, started)

    def _finish(self, receipt: SettlementReceipt, started: float) -> SettlementReceipt:
        receipt.elapsed_s = round(self.clock() - started, 3)
        return receipt
