"""Wires the agent, the settlement flow and the chat controller into one runnable unit.

`build_sim()` runs everything in memory (no chain, no network). `build_chain()` connects the
same objects to a deployment on HSK Chain or a local node.
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from .agent import AgentConfig, FxAgent
from .chat import ChatController
from .fxmath import to_rate_e18
from .rates import RateFeed, RateProvider, StaticRateProvider, default_providers
from .risk import RiskLimits
from .settlement import (
    BuyerAgent,
    BuyerPolicy,
    HspClient,
    MockHsp,
    SellerAgent,
    SettlementOrchestrator,
    SettlementReceipt,
)
from .sim import SimDesk, SimRegistry, SimVenue

USD = 10**6
KRW = 10**18
REPO_ROOT = Path(__file__).resolve().parents[2]
TX_HISTORY = 25
SELLER_WALLET = "0xSellerAgent"
BUYER_WALLET = "0xBuyerAgent"
DESK_USD_ACCOUNT = "0xWonWayDesk"


@dataclass
class Runtime:
    mode: str  # "sim" or "chain"
    agent: FxAgent
    chat: ChatController
    orchestrator: SettlementOrchestrator
    seller: SellerAgent
    buyer: BuyerAgent
    clock: Callable[[], float]
    rate_provider: StaticRateProvider | None = None  # sim only: lets a demo move the FX rate
    deployment: dict[str, Any] = field(default_factory=dict)
    explorer: str = ""
    tx_log: list[dict[str, Any]] = field(default_factory=list)  # chain mode: every confirmed transaction
    receipts: list[SettlementReceipt] = field(default_factory=list)
    lock: threading.RLock = field(default_factory=threading.RLock)
    _invoice_seq: int = 0

    def tick(self) -> dict[str, Any]:
        with self.lock:
            if self.chat.paused_by_chat:
                return {"kind": "halted", "reason": "paused from chat"}
            return self.agent.tick(self.clock())

    def new_invoice(self, usd_amount: float, description: str = "") -> SettlementReceipt:
        with self.lock:
            self._invoice_seq += 1
            first_tx = len(self.tx_log)
            tokens = self.agent.desk.tokens
            terms, invoice_id = self.seller.issue_terms(
                f"INV-{self._invoice_seq:04d}", int(usd_amount * tokens.usd_unit), self.clock(),
                description=description or "Export order",
            )
            receipt = self.orchestrator.settle(terms, invoice_id, self.buyer)
            receipt.txs = self.tx_log[first_tx:]
            self.receipts.append(receipt)
            return receipt

    def set_rate(self, krw_per_usd: float) -> None:
        if self.rate_provider is None:
            raise RuntimeError("the reference rate can only be moved by hand in sim mode")
        with self.lock:
            self.rate_provider.set(krw_per_usd)

    def state(self) -> dict[str, Any]:
        with self.lock:
            now = self.clock()
            tokens = self.agent.desk.tokens
            limits = self.agent.desk.limits()
            config = self.agent.config
            return {
                "mode": self.mode,
                "snapshot": self.agent.snapshot(now),
                "paused_by_chat": self.chat.paused_by_chat,
                "limits": {
                    "per_trade_cap_usd": limits.per_trade_cap_usd / tokens.usd_unit,
                    "daily_cap_usd": limits.daily_cap_usd / tokens.usd_unit,
                    "max_deviation_bps": limits.max_deviation_bps,
                    "max_drawdown_bps": limits.max_drawdown_bps,
                    "max_rate_age_s": limits.max_rate_age_s,
                },
                "config": {
                    "min_edge_bps": config.min_edge_bps,
                    "desk_spread_bps": config.desk_spread_bps,
                    "target_krw_share_bps": config.target_krw_share_bps,
                    "max_pool_share_bps": config.max_pool_share_bps,
                    "tick_interval_s": config.tick_interval_s,
                    "soft_per_trade_cap_usd": (config.soft_per_trade_cap_usd or 0) / tokens.usd_unit or None,
                },
                "journal": list(reversed(self.agent.journal.tail(40))),
                "receipts": [receipt_dict(r) for r in reversed(self.receipts[-10:])],
                # Invoice USD is paid through HSP, not into the desk contract, so the on-chain NAV
                # drops by what the desk paid out in KRW; this is the USD that came in for it.
                "hsp_usd_received": sum(r.usd_amount for r in self.receipts
                                        if r.status in ("settled", "partially_settled")),
                "deployment": self.deployment,
                "chain": self._chain_view() if self.mode == "chain" else None,
            }

    def _chain_view(self) -> dict[str, Any]:
        contracts = dict(self.deployment.get("contracts", {}))
        hskswap = self.deployment.get("hskswap") or {}
        return {
            "chain_id": self.deployment.get("chainId"),
            "explorer": self.explorer,
            "venue": f"HSKSwap V3 pool, fee {hskswap['fee'] / 10_000:g}%" if hskswap else "Demo pool (constant product)",
            "contracts": contracts,
            "tx_count": len(self.tx_log),
            "txs": list(reversed(self.tx_log[-TX_HISTORY:])),
        }


def receipt_dict(receipt: SettlementReceipt) -> dict[str, Any]:
    data = asdict(receipt)
    conversion = data.pop("conversion") or {}
    data["slices"] = conversion.get("slices", [])
    return data


def build_sim(start_rate: float = 1400.0, clock: Callable[[], float] | None = None,
              config: AgentConfig | None = None) -> Runtime:
    clock = clock or time.time
    now = clock()
    venue = SimVenue(1_000_000 * USD, int(1_000_000 * start_rate) * KRW)
    registry = SimRegistry()
    provider = StaticRateProvider(start_rate)
    limits = RiskLimits(per_trade_cap_usd=10_000 * USD, daily_cap_usd=200_000 * USD)
    desk = SimDesk(venue, registry, limits, to_rate_e18(start_rate), now,
                   usd=100_000 * USD, krw=int(100_000 * start_rate) * KRW)
    agent = FxAgent(RateFeed([provider], cache_ttl_s=0), venue, desk, registry, config=config)
    hsp = MockHsp({BUYER_WALLET: 1_000_000 * USD})
    return Runtime(
        mode="sim",
        agent=agent,
        chat=ChatController(agent, clock),
        orchestrator=SettlementOrchestrator(registry, hsp, agent, clock),
        seller=SellerAgent("Hanbit Cosmetics (Busan)", SELLER_WALLET, DESK_USD_ACCOUNT, registry),
        buyer=BuyerAgent("Harbour Trading (Hong Kong)", BUYER_WALLET, BuyerPolicy(max_payment_usd=100_000 * USD)),
        clock=clock,
        rate_provider=provider,
    )


def read_dotenv(path: str | Path) -> dict[str, str]:
    """Parse a .env file (KEY=VALUE lines, optional `export`, quotes and ` #` comments)."""
    values: dict[str, str] = {}
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return values
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        if key:
            values[key] = value
    return values


def resolve_deployment(name: str | None) -> Path:
    """Find a deployment file given as an absolute path, or relative to the working directory
    or the repository root (so the agent can be started from agent/ or from the repo root)."""
    path = Path(name or "deployments/133.json")
    candidates = [path] if path.is_absolute() else [Path.cwd() / path, REPO_ROOT / path]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"deployment file not found: {path} (run `npm run deploy:testnet` in contracts/)")


def build_chain(
    env: dict[str, str] | None = None,
    providers: list[RateProvider] | None = None,
    hsp: HspClient | None = None,
    seller_pay_to: str | None = None,
    buyer_wallet: str | None = None,
    merchant_name: str = "Team PJ",
) -> Runtime:
    """Connect to a deployment. Reads WONWAY_RPC, WONWAY_DEPLOYMENT, WONWAY_OPERATOR_KEY
    (or DEPLOYER_PRIVATE_KEY), and optionally WONWAY_SELLER_KEY and WONWAY_EXPLORER, from the
    environment and from the repository's .env (the environment wins).

    Without `hsp` the USD leg goes through the local HSP stand-in; `wonway hsp-pay` passes the
    live HSP client, the recipient the operator confirmed and the payer wallet. Every KRW leg
    and every record is on-chain either way.
    """
    from .onchain import connect

    if env is None:
        env = {**read_dotenv(REPO_ROOT / ".env"), **{k: v for k, v in os.environ.items() if v}}
    key = env.get("WONWAY_OPERATOR_KEY") or env.get("DEPLOYER_PRIVATE_KEY")
    if not key:
        raise RuntimeError("set WONWAY_OPERATOR_KEY (or DEPLOYER_PRIVATE_KEY) in .env")
    onchain = connect(
        env.get("WONWAY_RPC") or "https://testnet.hsk.xyz",
        resolve_deployment(env.get("WONWAY_DEPLOYMENT")),
        key,
        env.get("WONWAY_SELLER_KEY") or None,
        env.get("WONWAY_EXPLORER") or None,
    )
    feed = RateFeed(providers if providers is not None else default_providers(), cache_ttl_s=60)
    agent = FxAgent(feed, onchain.venue, onchain.desk, onchain.registry)
    seller_wallet = onchain.registry._seller.address
    buyer = buyer_wallet or BUYER_WALLET
    if hsp is None:
        hsp = MockHsp({buyer: 1_000_000 * 10**onchain.desk.tokens.usd_decimals})
    return Runtime(
        mode="chain",
        agent=agent,
        chat=ChatController(agent, time.time),
        orchestrator=SettlementOrchestrator(onchain.registry, hsp, agent, time.time, merchant_name=merchant_name),
        seller=SellerAgent("Hanbit Cosmetics (Busan)", seller_wallet, seller_pay_to or onchain.desk.address,
                           onchain.registry),
        buyer=BuyerAgent("Harbour Trading (Hong Kong)", buyer,
                         BuyerPolicy(max_payment_usd=100_000 * 10**onchain.desk.tokens.usd_decimals)),
        clock=time.time,
        deployment=onchain.deployment,
        explorer=onchain.explorer,
        tx_log=onchain.tx_log,
    )
