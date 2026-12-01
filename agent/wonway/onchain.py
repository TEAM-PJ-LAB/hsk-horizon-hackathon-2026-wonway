"""On-chain implementations of the agent's ports, on top of web3.py.

`connect()` reads a deployments/<chainId>.json file written by contracts/scripts/deploy.js and
returns a venue, a registry and a desk that the same FxAgent used in the simulator can drive.
Reverts are translated into DeskError/VenueError carrying the contract's custom error name.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eth_abi import decode as abi_decode
from eth_account import Account
from web3 import Web3
from web3.exceptions import ContractCustomError, ContractLogicError
from web3.logs import DISCARD

from .fxmath import cpmm_out, v3_virtual_reserves
from .ports import Balances, DeskError, PoolState, TokenSpec, VenueError
from .risk import RiskLimits

ABI_DIR = Path(__file__).parent / "abi"
# Official Blockscout explorers (docs.hskchain.net, Network Info).
EXPLORERS = {133: "https://testnet-explorer.hskchain.net", 177: "https://hsk.blockscout.com"}
STATUS_NAMES = ("none", "open", "paid", "settled", "cancelled")
VENUE_ERRORS = {"InsufficientOutput", "InsufficientLiquidity"}
# Uniswap V3 / HSKSwap periphery reverts with strings, not custom errors.
VENUE_REVERT_STRINGS = ("Too little received",)


def load_abi(name: str) -> list[dict[str, Any]]:
    return json.loads((ABI_DIR / f"{name}.json").read_text())


def explorer_url(chain_id: int, override: str | None = None) -> str:
    """Base URL of the block explorer for a chain ('' when unknown, e.g. a local node)."""
    return (override or EXPLORERS.get(chain_id, "")).rstrip("/")


def _bytes32(value: str) -> bytes:
    raw = bytes.fromhex(value[2:] if value.startswith("0x") else value)
    if len(raw) != 32:
        raise ValueError("expected a 32-byte hex value")
    return raw


class Chain:
    """One signer on one RPC endpoint. Every confirmed transaction is appended to `tx_log`,
    which several signers on the same deployment can share."""

    def __init__(self, w3: Web3, private_key: str, error_abis: list[list[dict[str, Any]]],
                 tx_log: list[dict[str, Any]] | None = None) -> None:
        self.w3 = w3
        self.account = Account.from_key(private_key)
        self.address = self.account.address
        self.chain_id = w3.eth.chain_id
        self.tx_log: list[dict[str, Any]] = tx_log if tx_log is not None else []
        self._errors: dict[str, tuple[str, list[str]]] = {}
        for abi in error_abis:
            for item in abi:
                if item.get("type") == "error":
                    types = [arg["type"] for arg in item["inputs"]]
                    selector = Web3.keccak(text=f"{item['name']}({','.join(types)})")[:4].hex()
                    self._errors[selector.removeprefix("0x")] = (item["name"], types)

    def contract(self, address: str, abi_name: str):
        return self.w3.eth.contract(address=Web3.to_checksum_address(address), abi=load_abi(abi_name))

    def describe_revert(self, exc: Exception) -> str:
        """Decode a revert into `ErrorName(args)`. Nodes report the revert data in different
        places (a hex string, or a dict with a `data` field), so look in all of them."""
        for candidate in (getattr(exc, "data", None), *exc.args):
            if isinstance(candidate, dict):
                candidate = candidate.get("data")
            if not (isinstance(candidate, str) and candidate.startswith("0x") and len(candidate) >= 10):
                continue
            known = self._errors.get(candidate[2:10])
            if known:
                name, types = known
                args = abi_decode(types, bytes.fromhex(candidate[10:])) if types else ()
                return f"{name}({', '.join(str(a) for a in args)})"
        return str(exc)

    def transact(self, function) -> Any:
        """Build, sign, send and wait. Raises DeskError/VenueError with the decoded revert reason."""
        try:
            tx = function.build_transaction(
                {
                    "from": self.address,
                    "nonce": self.w3.eth.get_transaction_count(self.address, "pending"),
                    "chainId": self.chain_id,
                    "gasPrice": self.w3.eth.gas_price,
                }
            )
        except (ContractCustomError, ContractLogicError) as exc:
            reason = self.describe_revert(exc)
            venue_side = reason.split("(")[0] in VENUE_ERRORS or any(m in reason for m in VENUE_REVERT_STRINGS)
            error = VenueError if venue_side else DeskError
            raise error(reason) from exc
        tx["gas"] = tx["gas"] * 12 // 10  # headroom over the estimate
        signed = self.account.sign_transaction(tx)
        receipt = self.w3.eth.wait_for_transaction_receipt(self.w3.eth.send_raw_transaction(signed.raw_transaction))
        tx_hash = Web3.to_hex(receipt["transactionHash"])
        if receipt["status"] != 1:
            raise DeskError(f"transaction reverted: {tx_hash}")
        self.tx_log.append({
            "t": time.time(), "fn": function.fn_name, "hash": tx_hash, "from": self.address,
            "block": receipt["blockNumber"], "gas_used": receipt["gasUsed"],
        })
        return receipt


class OnchainVenue:
    """DemoPool as a Venue."""

    def __init__(self, chain: Chain, pool_address: str, usd_address: str) -> None:
        self._pool = chain.contract(pool_address, "DemoPool")
        self._usd = Web3.to_checksum_address(usd_address)
        token0, token1 = self._pool.functions.token0().call(), self._pool.functions.token1().call()
        self._krw = token1 if token0 == self._usd else token0
        self._usd_is_token0 = token0 == self._usd
        self._fee_bps = self._pool.functions.FEE_BPS().call()

    def state(self) -> PoolState:
        r0, r1 = self._pool.functions.getReserves().call()
        reserve_usd, reserve_krw = (r0, r1) if self._usd_is_token0 else (r1, r0)
        return PoolState(reserve_usd, reserve_krw, self._fee_bps)

    def quote(self, usd_to_krw: bool, amount_in: int) -> int:
        token_in = self._usd if usd_to_krw else self._krw
        return self._pool.functions.getAmountOut(token_in, amount_in).call()


class OnchainV3Venue:
    """An HSKSwap (Uniswap V3) pool as a Venue.

    `state()` reports the pool's virtual reserves at the current price, so the agent's pool rate
    and constant-product sizing work unchanged inside the active range. `quote()` asks QuoterV2
    for the exact output, ticks and fees included.
    """

    def __init__(self, chain: Chain, pool_address: str, usd_address: str, quoter_address: str | None = None) -> None:
        self._pool = chain.contract(pool_address, "UniswapV3Pool")
        self._quoter = chain.contract(quoter_address, "QuoterV2") if quoter_address else None
        self._usd = Web3.to_checksum_address(usd_address)
        token0, token1 = self._pool.functions.token0().call(), self._pool.functions.token1().call()
        if self._usd not in (token0, token1):
            raise DeskError(f"pool {pool_address} does not trade {usd_address}")
        self._usd_is_token0 = token0 == self._usd
        self._krw = token1 if self._usd_is_token0 else token0
        self.fee = self._pool.functions.fee().call()  # hundredths of a bip: 500 = 0.05%
        self._fee_bps = self.fee // 100
        self.address = self._pool.address

    def state(self) -> PoolState:
        sqrt_price_x96 = self._pool.functions.slot0().call()[0]
        x0, y1 = v3_virtual_reserves(sqrt_price_x96, self._pool.functions.liquidity().call())
        reserve_usd, reserve_krw = (x0, y1) if self._usd_is_token0 else (y1, x0)
        return PoolState(reserve_usd, reserve_krw, self._fee_bps)

    def quote(self, usd_to_krw: bool, amount_in: int) -> int:
        token_in, token_out = (self._usd, self._krw) if usd_to_krw else (self._krw, self._usd)
        if self._quoter is None:
            s = self.state()
            reserve_in, reserve_out = (s.reserve_usd, s.reserve_krw) if usd_to_krw else (s.reserve_krw, s.reserve_usd)
            return cpmm_out(amount_in, reserve_in, reserve_out, s.fee_bps)
        params = (token_in, token_out, amount_in, self.fee, 0)
        return self._quoter.functions.quoteExactInputSingle(params).call()[0]


@dataclass(frozen=True)
class InvoiceView:
    payee: str
    payer: str
    usd_amount: int
    usd_filled: int
    krw_delivered: int
    expiry: float
    terms_hash: str
    payment_ref: str
    status: str


class OnchainRegistry:
    """SettlementRegistry as a Registry and an InvoiceBook."""

    def __init__(self, seller_chain: Chain, attester_chain: Chain, registry_address: str) -> None:
        self._seller = seller_chain
        self._attester = attester_chain
        self._read = attester_chain.contract(registry_address, "SettlementRegistry")
        self._as_seller = seller_chain.contract(registry_address, "SettlementRegistry")

    def status(self, invoice_id: str) -> str:
        return STATUS_NAMES[self._read.functions.statusOf(_bytes32(invoice_id)).call()]

    def remaining_usd(self, invoice_id: str) -> int:
        return self._read.functions.remainingUsd(_bytes32(invoice_id)).call()

    def get(self, invoice_id: str) -> InvoiceView | None:
        inv = self._read.functions.getInvoice(_bytes32(invoice_id)).call()
        (payee, payer, usd_amount, usd_filled, krw_delivered, _created, expiry, _paid, _settled,
         terms_hash, payment_ref, status) = inv
        if status == 0:
            return None
        return InvoiceView(payee, payer, usd_amount, usd_filled, krw_delivered, float(expiry),
                           "0x" + terms_hash.hex(), "0x" + payment_ref.hex(), STATUS_NAMES[status])

    def register_invoice(self, payee: str, terms_hash: str, usd_amount: int, expiry: float, nonce: int, now: float) -> str:
        if Web3.to_checksum_address(payee) != self._seller.address:
            raise DeskError("registerInvoice must be sent by the payee wallet")
        terms = _bytes32(terms_hash)
        invoice_id = self._read.functions.computeInvoiceId(self._seller.address, terms, nonce).call()
        self._seller.transact(self._as_seller.functions.registerInvoice(terms, usd_amount, int(expiry), nonce))
        return "0x" + invoice_id.hex()

    def attest_payment(self, invoice_id: str, payment_ref: str, payer: str, now: float) -> None:
        payer_address = Web3.to_checksum_address(payer) if Web3.is_address(payer) else self._attester.address
        self._attester.transact(
            self._read.functions.attestPayment(_bytes32(invoice_id), _bytes32(payment_ref), payer_address)
        )


class OnchainDesk:
    """FxDesk as a Desk. The signer must be the desk's operator and rate updater."""

    def __init__(self, chain: Chain, desk_address: str) -> None:
        self._chain = chain
        self._desk = chain.contract(desk_address, "FxDesk")
        self._usd = chain.contract(self._desk.functions.usd().call(), "TestToken")
        self._krw = chain.contract(self._desk.functions.krw().call(), "TestToken")
        self.address = self._desk.address
        self.tokens = TokenSpec(self._usd.functions.decimals().call(), self._krw.functions.decimals().call())

    # ---------------------------------------------------------------- views

    def limits(self) -> RiskLimits:
        per_trade, daily, deviation, _jump, drawdown, rate_age = self._desk.functions.limits().call()
        return RiskLimits(per_trade, daily, deviation, drawdown, rate_age)

    def balances(self) -> Balances:
        return Balances(
            self._usd.functions.balanceOf(self.address).call(),
            self._krw.functions.balanceOf(self.address).call(),
        )

    def ref_rate(self) -> tuple[int, float]:
        return self._desk.functions.refRateE18().call(), float(self._desk.functions.refRateUpdatedAt().call())

    def paused(self) -> bool:
        return self._desk.functions.paused().call()

    def remaining_daily_usd(self, now: float) -> int:
        return self._desk.functions.remainingDailyUsd().call()

    def nav_usd(self) -> int:
        return self._desk.functions.navUsd().call()

    # ---------------------------------------------------------------- operator actions

    def update_rate(self, rate_e18: int, now: float) -> None:
        self._chain.transact(self._desk.functions.updateRate(rate_e18))

    def swap(self, usd_to_krw: bool, amount_in: int, min_out: int, now: float) -> int:
        receipt = self._chain.transact(self._desk.functions.swap(usd_to_krw, amount_in, min_out))
        return self._event_arg(receipt, "Swapped", "amountOut")

    def fill_invoice(self, invoice_id: str, usd_in: int, min_krw_out: int, now: float) -> int:
        receipt = self._chain.transact(self._desk.functions.fillInvoice(_bytes32(invoice_id), usd_in, min_krw_out))
        return self._event_arg(receipt, "InvoiceFilled", "krwOut")

    def fill_invoice_internal(self, invoice_id: str, usd_in: int, krw_out: int, now: float) -> int:
        receipt = self._chain.transact(self._desk.functions.fillInvoiceInternal(_bytes32(invoice_id), usd_in, krw_out))
        return self._event_arg(receipt, "InvoiceFilled", "krwOut")

    def _event_arg(self, receipt: Any, event: str, arg: str) -> int:
        logs = getattr(self._desk.events, event)().process_receipt(receipt, errors=DISCARD)
        if not logs:
            raise DeskError(f"{event} event missing from transaction")
        return logs[0]["args"][arg]


@dataclass
class Onchain:
    chain: Chain
    venue: OnchainVenue | OnchainV3Venue
    registry: OnchainRegistry
    desk: OnchainDesk
    deployment: dict[str, Any]
    explorer: str = ""
    tx_log: list[dict[str, Any]] = field(default_factory=list)


def connect(rpc_url: str, deployment_file: str | Path, operator_key: str, seller_key: str | None = None,
            explorer: str | None = None) -> Onchain:
    """Wire the ports to a deployment. The operator key also acts as rate updater and attester."""
    deployment = json.loads(Path(deployment_file).read_text())
    w3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": 30}))
    if w3.eth.chain_id != deployment["chainId"]:
        raise DeskError(f"RPC chain id {w3.eth.chain_id} does not match deployment chain id {deployment['chainId']}")
    abis = [load_abi(name) for name in ("FxDesk", "SettlementRegistry", "DemoPool", "TestToken")]
    tx_log: list[dict[str, Any]] = []
    operator = Chain(w3, operator_key, abis, tx_log)
    seller = Chain(w3, seller_key, abis, tx_log) if seller_key else operator
    contracts = deployment["contracts"]
    if deployment.get("venue") == "hskswap":
        venue = OnchainV3Venue(operator, contracts["HSKSwapPool"], contracts["tUSD"], deployment["hskswap"].get("quoter"))
    else:
        venue = OnchainVenue(operator, contracts["DemoPool"], contracts["tUSD"])
    return Onchain(
        chain=operator,
        venue=venue,
        registry=OnchainRegistry(seller, operator, contracts["SettlementRegistry"]),
        desk=OnchainDesk(operator, contracts["FxDesk"]),
        deployment=deployment,
        explorer=explorer_url(deployment["chainId"], explorer),
        tx_log=tx_log,
    )
