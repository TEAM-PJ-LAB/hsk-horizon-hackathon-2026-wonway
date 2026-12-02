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
import time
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
        self,
        terms: PaymentTerms,
        chain_config: dict[str, Any],
        usd_decimals: int = 6,
        prefer: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Turn accepted terms into an HSP Cart Mandate.

        Network and token values are copied from HSP's own `get_chain_config` response and
        never chosen from memory; `prefer` (chain_id, address) picks the token the payer holds.
        `merchant_authorization` is deliberately absent: HSP adds it. The layout follows the live
        `create_order` schema: `supported_methods` is the x402 URL as a string, and `details.id`
        becomes HSP's payment_request_id, which must be unique per merchant, so it carries a
        fragment of the terms hash.
        """
        amount = terms.usd_amount / 10**usd_decimals
        expiry = datetime.fromtimestamp(terms.expiry, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {
            "contents": {
                "id": terms.terms_hash(),
                "user_cart_confirmation_required": True,
                "cart_expiry": expiry,
                "payment_request": {
                    "method_data": [
                        {
                            "supported_methods": X402_METHOD,
                            "data": {"x402Version": 2, **_payment_target(chain_config, prefer)},
                        }
                    ],
                    "details": {
                        "id": f"{terms.invoice_no}-{terms.terms_hash()[2:12]}",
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


def _payment_target(chain_config: dict[str, Any], prefer: dict[str, Any] | None = None) -> dict[str, Any]:
    """Pick the network/token pair to pay with from HSP's chain configuration.

    The live gateway lists `networks[]` and `tokens[]` side by side, joined on chain_id; the
    stand-in nests tokens under each network. Only enabled stablecoins paid with EIP-3009 are
    eligible, and `prefer` narrows the choice to one chain and token contract.
    """
    candidates = _token_candidates(chain_config)
    for network, chain_id, token in candidates:
        if not network or not token.get("is_stablecoin", True):
            continue
        if token.get("payment_protocol", "eip3009") != "eip3009":
            continue
        if prefer and prefer.get("chain_id") is not None and chain_id != prefer["chain_id"]:
            continue
        if prefer and prefer.get("address") and str(token.get("address", "")).lower() != prefer["address"].lower():
            continue
        return {
            "network": network,
            "chain_id": chain_id,
            "contract_address": token.get("address"),
            "coin": token.get("symbol") or token.get("coin"),
        }
    suffix = " matching the configured token" if prefer and candidates else ""
    raise HspError(f"HSP chain configuration lists no payable token{suffix}")


def _token_candidates(chain_config: dict[str, Any]) -> list[tuple[Any, Any, dict[str, Any]]]:
    networks = chain_config.get("networks") or []
    if "tokens" in chain_config:
        names = {n.get("chain_id"): n.get("name") or n.get("network") for n in networks}
        return [(names.get(t.get("chain_id")), t.get("chain_id"), t) for t in chain_config.get("tokens") or []]
    return [
        (n.get("network") or n.get("name"), n.get("chain_id"), t)
        for n in (networks or [chain_config])
        for t in n.get("tokens", [])
    ]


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


# HSP payment statuses in the order a payment moves through them.
HSP_STATUS_ORDER = (
    "payment-required",
    "payment-submitted",
    "payment-verified",
    "payment-processing",
    "payment-timeout",
    "payment-included",
    "payment-safe",
    "payment-finalized",
)


class HspMcpClient:
    """HSP Agentic Payment over MCP (QA environment; the caller's IP must be allowlisted).

    `call` is a function `(tool_name, arguments) -> result` (see `wonway.hsp_mcp.call_tool`).
    `pay` runs the published flow: get_order -> prepare_payment (HSP locks a 5-minute quote and
    returns EIP-712 data) -> operator confirmation -> wallet signature -> finalize_payment ->
    submit_payment -> query_payment until the payment reaches `settle_at`. The server builds
    the x402 payload, the hashes and the user_authorization JWT; this client only signs the
    EIP-712 data it is given, and never sends a private key anywhere.

    `confirm(summary) -> bool` shows the operator the recipient, the payer and the exact token
    amount before anything is signed; `signer(eip712) -> "0x..."` signs with the payer wallet.
    """

    def __init__(
        self,
        call: Callable[[str, dict[str, Any]], Any],
        tool_names: list[str] | None = None,
        *,
        signer: Callable[[dict[str, Any]], str] | None = None,
        confirm: Callable[[dict[str, Any]], bool] | None = None,
        prefer: dict[str, Any] | None = None,
        settle_at: str = "payment-safe",
        poll_s: float = 5.0,
        timeout_s: float = 900.0,
        sleep: Callable[[float], Any] = time.sleep,
        clock: Callable[[], float] = time.time,
        log: Callable[[str, dict[str, Any], Any], Any] | None = None,
    ) -> None:
        if tool_names is not None:
            missing = [name for name in HSP_TOOLS if name not in tool_names]
            if missing:
                raise HspError(f"HSP server is missing required tools: {', '.join(missing)}")
        if settle_at not in HSP_STATUS_ORDER:
            raise ValueError(f"unknown HSP status {settle_at}")
        self._raw_call = call
        self._signer = signer
        self._confirm = confirm
        self.prefer = prefer
        self._settle_rank = HSP_STATUS_ORDER.index(settle_at)
        self._poll_s = poll_s
        self._timeout_s = timeout_s
        self._sleep = sleep
        self._clock = clock
        self._log = log
        self._chain_config: dict[str, Any] | None = None
        self._merchants: dict[str, str] = {}  # payment_request_id -> merchant name used to create it

    def _call(self, name: str, arguments: dict[str, Any]) -> Any:
        try:
            result = self._raw_call(name, arguments)
        except (RuntimeError, OSError) as exc:  # transport and tool errors surface as payment failures
            if self._log is not None:
                self._log(name, arguments, {"error": str(exc)})
            raise HspError(str(exc)) from exc
        if self._log is not None:
            self._log(name, arguments, result)
        return result

    def get_chain_config(self) -> dict[str, Any]:
        self._chain_config = _as_dict(self._call("get_chain_config", {}))
        return self._chain_config

    def create_order(self, merchant_name: str, pay_to: str, cart_mandate: dict[str, Any]) -> dict[str, Any]:
        order = _as_dict(
            self._call("create_order", {"merchant_name": merchant_name, "pay_to": pay_to, "cart_mandate": cart_mandate})
        )
        request_id = _find(order, "payment_request_id") or _find(cart_mandate, "id", under="details")
        if request_id:
            self._merchants[str(request_id)] = merchant_name
        order.setdefault("merchant_name", merchant_name)
        order.setdefault("pay_to", pay_to)
        return order

    def get_order(self, arguments: dict[str, Any]) -> dict[str, Any]:
        return _as_dict(self._call("get_order", arguments))

    def pay(self, order: dict[str, Any], payer: str) -> dict[str, Any]:
        flow_id = _find(order, "flow_id")
        request_id = _find(order, "payment_request_id")
        if not flow_id or not request_id:
            raise HspError("create_order returned no flow_id or payment_request_id")
        fetched = self.get_order({"flow_id": flow_id})  # HSP requires reading the order before signing
        method = _first_method(fetched) or _first_method(order) or {}
        protocol = self._protocol_for(method)
        prepared = _as_dict(self._call("prepare_payment", {"flow_id": flow_id, "payer": payer, "protocol": protocol}))
        for key in ("eip712", "cart_hash", "token_total_raw", "payment_payload", "payment_mandate_contents"):
            if key not in prepared:
                raise HspError(f"prepare_payment returned no {key}")

        summary = {
            "merchant_name": self._merchants.get(str(request_id), order.get("merchant_name")),
            "pay_to": method.get("pay_to") or order.get("pay_to"),
            "payer": payer,
            "network": method.get("network"),
            "chain_id": method.get("chain_id"),
            "token": method.get("contract_address"),
            "coin": method.get("coin"),
            "token_total_raw": prepared["token_total_raw"],
            "quote_expires_at": prepared.get("quote_expires_at"),
            "payment_request_id": request_id,
        }
        if self._confirm is None or not self._confirm(summary):
            raise HspError("payment was not confirmed by the operator")
        if self._signer is None:
            raise HspError("no payer signer is configured")
        signature = self._signer(prepared["eip712"])

        final = _as_dict(self._call("finalize_payment", {
            "signature": signature,
            "payment_payload": prepared["payment_payload"],
            "payment_mandate_contents": prepared["payment_mandate_contents"],
            "cart_hash": prepared["cart_hash"],
        }))
        mandate_json = final.get("payment_mandate_json") or _find(final, "payment_mandate_json")
        if mandate_json is None:
            raise HspError("finalize_payment returned no payment_mandate_json")
        if not isinstance(mandate_json, str):
            mandate_json = json.dumps(mandate_json, separators=(",", ":"))
        submitted = self._call("submit_payment", {"payment_mandate_json": mandate_json})

        payment = self._wait(str(request_id))
        payment["flow_id"] = flow_id
        payment["submit"] = submitted
        return payment

    def query_payment(self, payment_id: str) -> dict[str, Any]:
        raw = _as_dict(self._call("query_payment", {
            "payment_request_id": payment_id,
            "expected_merchant_name": self._merchants.get(payment_id, ""),
        }))
        hsp_status = str(_find(raw, "status") or "")
        rank = HSP_STATUS_ORDER.index(hsp_status) if hsp_status in HSP_STATUS_ORDER else -1
        verified = _find(raw, "attribution_verified")
        if hsp_status == "payment-failed":
            status, reason = "failed", str(_find(raw, "reason") or _find(raw, "message") or "HSP reported payment-failed")
        elif verified is False:
            status, reason = "failed", "HSP could not attribute the payment to this merchant"
        elif rank >= self._settle_rank:
            status, reason = "success", ""
        else:
            status, reason = "pending", f"HSP status {hsp_status or 'unknown'}"
        return {
            "payment_id": payment_id,
            "status": status,
            "hsp_status": hsp_status,
            "reason": reason,
            "tx_hash": (_find(raw, "tx_hash") or _find(raw, "tx_signature") or _find(raw, "transaction_hash")
                        or _find(raw, "txHash") or ""),
            "raw": raw,
        }

    def _wait(self, request_id: str) -> dict[str, Any]:
        deadline = self._clock() + self._timeout_s
        while True:
            payment = self.query_payment(request_id)
            if payment["status"] != "pending":
                return payment
            if self._clock() >= deadline:
                payment["status"] = "failed"
                payment["reason"] = f"timed out waiting for HSP ({payment['hsp_status'] or 'no status'})"
                return payment
            self._sleep(self._poll_s)

    def _protocol_for(self, method: dict[str, Any]) -> str:
        config = self._chain_config or self.get_chain_config()
        address = str(method.get("contract_address", "")).lower()
        for _network, chain_id, token in _token_candidates(config):
            if str(token.get("address", "")).lower() == address and chain_id == method.get("chain_id"):
                return token.get("payment_protocol") or "eip3009"
        return "eip3009"


def _first_method(order: dict[str, Any]) -> dict[str, Any] | None:
    methods = _find(order, "method_data")
    if isinstance(methods, list) and methods:
        item = methods[0]
        if isinstance(item, dict):
            return item.get("data") if isinstance(item.get("data"), dict) else item
    return None


def _find(value: Any, key: str, under: str | None = None) -> Any:
    """Depth-first search for `key` in nested dicts and lists (optionally inside an `under` dict)."""
    if isinstance(value, dict):
        if under is None and key in value:
            return value[key]
        for name, child in value.items():
            found = _find(child, key, None if name == under else under)
            if found is not None:
                return found
    elif isinstance(value, list):
        for child in value:
            found = _find(child, key, under)
            if found is not None:
                return found
    return None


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
    payment_tx: str = ""  # live HSP: the stablecoin transfer on the payment network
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
            mandate = buyer.build_cart_mandate(
                terms, self.hsp.get_chain_config(), tokens.usd_decimals, getattr(self.hsp, "prefer", None)
            )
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
        receipt.payment_tx = payment.get("tx_hash") or ""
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
