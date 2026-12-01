"""Integration test against a local Hardhat node.

Skipped unless WONWAY_LOCAL_RPC points at a node where contracts/scripts/deploy.js has run:

    cd contracts && npm run node          # terminal 1
    cd contracts && npm run deploy:local  # terminal 2
    cd agent && WONWAY_LOCAL_RPC=http://127.0.0.1:8545 python -m pytest tests/test_onchain_local.py
"""

import json
import os
import time
from pathlib import Path

import pytest

pytest.importorskip("web3")
RPC = os.environ.get("WONWAY_LOCAL_RPC")

from wonway.agent import FxAgent  # noqa: E402
from wonway.ports import DeskError, VenueError  # noqa: E402
from wonway.rates import RateFeed, StaticRateProvider  # noqa: E402
from wonway.settlement import BuyerAgent, BuyerPolicy, MockHsp, SellerAgent, SettlementOrchestrator  # noqa: E402

USD = 10**6
KRW = 10**18
DEPLOYMENT = Path(__file__).resolve().parents[2] / "deployments" / "31337.json"
VENUE = json.loads(DEPLOYMENT.read_text()).get("venue") if DEPLOYMENT.exists() else None
pytestmark = [
    pytest.mark.skipif(not RPC, reason="WONWAY_LOCAL_RPC is not set"),
    # These numbers assume deploy.js's demo pool; scripts/hskswap.js moves the venue
    # (tests/test_onchain_local_hskswap.py covers that state).
    pytest.mark.skipif(VENUE not in (None, "demo-pool"), reason="local deployment trades on HSKSwap"),
]
# Hardhat's built-in development accounts (public test keys, local node only).
OWNER_KEY = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"
SELLER_KEY = "0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d"


@pytest.fixture(scope="module")
def world():
    from wonway.onchain import connect

    onchain = connect(RPC, DEPLOYMENT, OWNER_KEY, SELLER_KEY)
    provider = StaticRateProvider(1400)
    agent = FxAgent(RateFeed([provider], cache_ttl_s=0), onchain.venue, onchain.desk, onchain.registry)
    return onchain, provider, agent


def test_ports_read_the_deployed_state(world):
    onchain, _, agent = world
    assert onchain.desk.tokens.usd_decimals == 6 and onchain.desk.tokens.krw_decimals == 18
    assert onchain.venue.state().fee_bps == 30
    limits = onchain.desk.limits()
    assert limits.per_trade_cap_usd == 10_000 * USD and limits.max_deviation_bps == 100
    snap = agent.snapshot(time.time())
    assert snap["ref_rate"] == 1400.0 and snap["pool_rate"] == 1400.0
    assert snap["nav_usd"] == 200_000 and snap["krw_share_bps"] == 5_000
    assert not onchain.desk.paused()


def test_reverts_surface_the_contract_error_name(world):
    onchain, _, _ = world
    with pytest.raises(DeskError, match=r"PerTradeCapExceeded\(10001000000, 10000000000\)"):
        onchain.desk.swap(True, 10_001 * USD, 0, time.time())
    with pytest.raises(DeskError, match="MinOutBelowGuard"):
        onchain.desk.swap(True, 1_000 * USD, 0, time.time())
    floor = 14_000_000 * KRW * 99 // 100
    with pytest.raises(VenueError, match="InsufficientOutput"):
        onchain.desk.swap(True, 10_000 * USD, floor, time.time())
    with pytest.raises(DeskError, match="RateJumpTooLarge"):
        onchain.desk.update_rate(1_500 * 10**18, time.time())


def test_invoice_settles_on_chain_end_to_end(world):
    onchain, _, agent = world
    seller_wallet = onchain.registry._seller.address
    buyer_wallet = "0xBuyerAgentWallet"
    hsp = MockHsp({buyer_wallet: 50_000 * USD})
    seller = SellerAgent("Hanbit Cosmetics", seller_wallet, onchain.desk.address, onchain.registry)
    buyer = BuyerAgent("Harbour Trading HK", buyer_wallet, BuyerPolicy(max_payment_usd=25_000 * USD))
    orchestrator = SettlementOrchestrator(onchain.registry, hsp, agent, time.time)

    terms, invoice_id = seller.issue_terms("INV-LOCAL-1", 20_000 * USD, time.time(), description="K-beauty order")
    assert onchain.registry.status(invoice_id) == "open"
    assert onchain.registry.get(invoice_id).terms_hash == terms.terms_hash()

    krw_token = onchain.desk._krw
    before = krw_token.functions.balanceOf(seller_wallet).call()
    receipt = orchestrator.settle(terms, invoice_id, buyer)

    assert receipt.status == "settled", receipt.problems
    assert onchain.registry.status(invoice_id) == "settled"
    assert krw_token.functions.balanceOf(seller_wallet).call() - before == 27_944_000 * KRW
    assert receipt.effective_rate == 1397.2 and receipt.cost_bps == 20
    assert [s["route"] for s in receipt.conversion.slices] == ["inventory", "inventory"]
    record = onchain.registry.get(invoice_id)
    assert record.payment_ref == receipt.payment_ref and record.krw_delivered == 27_944_000 * KRW
    assert not onchain.desk.paused()


def test_agent_captures_the_spread_on_chain(world):
    onchain, provider, agent = world
    provider.set(1380)  # the pool still pays ~1,400 KRW per USD
    nav_before = onchain.desk.nav_usd()

    entry = agent.tick(time.time())
    assert entry["kind"] == "trade" and entry["side"] == "buy_krw"
    assert entry["profit_usd"] > 0
    assert onchain.desk.ref_rate()[0] == 1380 * 10**18
    assert onchain.desk.nav_usd() > nav_before
    assert not onchain.desk.paused()


def test_every_transaction_is_logged_with_its_hash(world):
    onchain, _, _ = world
    fns = {tx["fn"] for tx in onchain.tx_log}
    assert {"registerInvoice", "attestPayment", "fillInvoiceInternal", "updateRate", "swap"} <= fns
    w3 = onchain.chain.w3
    for tx in onchain.tx_log:
        assert tx["hash"].startswith("0x") and len(tx["hash"]) == 66
        assert w3.eth.get_transaction_receipt(tx["hash"])["blockNumber"] == tx["block"]
    seller = onchain.registry._seller.address
    assert all(tx["from"] == seller for tx in onchain.tx_log if tx["fn"] == "registerInvoice")
    assert onchain.explorer == ""  # a local node has no public explorer


def test_chain_runtime_attaches_transactions_to_each_invoice(world):
    from wonway.runtime import build_chain, receipt_dict

    env = {"WONWAY_RPC": RPC, "WONWAY_DEPLOYMENT": str(DEPLOYMENT),
           "WONWAY_OPERATOR_KEY": OWNER_KEY, "WONWAY_SELLER_KEY": SELLER_KEY}
    rt = build_chain(env, providers=[StaticRateProvider(1380)])
    receipt = rt.new_invoice(1_000, "chain runtime check")

    assert receipt.status == "settled", receipt.problems
    assert [tx["fn"] for tx in receipt.txs][:2] == ["registerInvoice", "attestPayment"]
    assert receipt.txs[-1]["fn"] in ("fillInvoiceInternal", "fillInvoice")
    assert receipt_dict(receipt)["txs"] == receipt.txs
    chain = rt.state()["chain"]
    assert chain["chain_id"] == 31337 and chain["explorer"] == ""
    assert chain["tx_count"] == len(receipt.txs) and chain["txs"][0]["hash"] == receipt.txs[-1]["hash"]
    assert chain["contracts"]["FxDesk"] == rt.deployment["contracts"]["FxDesk"]
