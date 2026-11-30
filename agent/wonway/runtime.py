"""Wires the agent, the settlement flow and the chat controller into one runnable unit.

`build_sim()` runs everything in memory (no chain, no network). `build_chain()` connects the
same objects to a deployment on HSK Chain or a local node.
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from .agent import AgentConfig, FxAgent
from .chat import ChatController
from .fxmath import to_rate_e18
from .rates import RateFeed, StaticRateProvider, default_providers
from .risk import RiskLimits
from .settlement import BuyerAgent, BuyerPolicy, MockHsp, SellerAgent, SettlementOrchestrator, SettlementReceipt
from .sim import SimDesk, SimRegistry, SimVenue

USD = 10**6
KRW = 10**18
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
            tokens = self.agent.desk.tokens
            terms, invoice_id = self.seller.issue_terms(
                f"INV-{self._invoice_seq:04d}", int(usd_amount * tokens.usd_unit), self.clock(),
                description=description or "Export order",
            )
            receipt = self.orchestrator.settle(terms, invoice_id, self.buyer)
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
                "deployment": self.deployment,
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


def build_chain(env: dict[str, str] | None = None) -> Runtime:
    """Connect to a deployment. Reads WONWAY_RPC, WONWAY_DEPLOYMENT, WONWAY_OPERATOR_KEY
    (or DEPLOYER_PRIVATE_KEY) and optionally WONWAY_SELLER_KEY.

    The USD leg still goes through the local HSP stand-in until the live HSP signing flow
    is wired (see settlement.HspMcpClient); every KRW leg and every record is on-chain.
    """
    from .onchain import connect

    env = dict(os.environ if env is None else env)
    key = env.get("WONWAY_OPERATOR_KEY") or env.get("DEPLOYER_PRIVATE_KEY")
    if not key:
        raise RuntimeError("set WONWAY_OPERATOR_KEY (or DEPLOYER_PRIVATE_KEY) in .env")
    onchain = connect(
        env.get("WONWAY_RPC", "https://testnet.hsk.xyz"),
        env.get("WONWAY_DEPLOYMENT", "deployments/133.json"),
        key,
        env.get("WONWAY_SELLER_KEY") or None,
    )
    agent = FxAgent(RateFeed(default_providers(), cache_ttl_s=60), onchain.venue, onchain.desk, onchain.registry)
    seller_wallet = onchain.registry._seller.address
    hsp = MockHsp({BUYER_WALLET: 1_000_000 * 10**onchain.desk.tokens.usd_decimals})
    return Runtime(
        mode="chain",
        agent=agent,
        chat=ChatController(agent, time.time),
        orchestrator=SettlementOrchestrator(onchain.registry, hsp, agent, time.time),
        seller=SellerAgent("Hanbit Cosmetics (Busan)", seller_wallet, onchain.desk.address, onchain.registry),
        buyer=BuyerAgent("Harbour Trading (Hong Kong)", BUYER_WALLET,
                         BuyerPolicy(max_payment_usd=100_000 * 10**onchain.desk.tokens.usd_decimals)),
        clock=time.time,
        deployment=onchain.deployment,
    )
