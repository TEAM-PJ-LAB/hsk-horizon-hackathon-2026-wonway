"""Integration test of the HSKSwap (Uniswap V3) venue against a local Hardhat node.

Skipped unless WONWAY_LOCAL_RPC points at a node where deploy.js and then hskswap.js have run:

    cd contracts && npm run node                                    # terminal 1
    cd contracts && npm run deploy:local && npm run hskswap:local   # terminal 2
    cd agent && WONWAY_LOCAL_RPC=http://127.0.0.1:8545 python -m pytest tests/test_onchain_local_hskswap.py
"""

import json
import os
import time
from pathlib import Path

import pytest

pytest.importorskip("web3")
RPC = os.environ.get("WONWAY_LOCAL_RPC")
DEPLOYMENT = Path(__file__).resolve().parents[2] / "deployments" / "31337.json"
VENUE = json.loads(DEPLOYMENT.read_text()).get("venue") if DEPLOYMENT.exists() else None
pytestmark = [
    pytest.mark.skipif(not RPC, reason="WONWAY_LOCAL_RPC is not set"),
    pytest.mark.skipif(VENUE != "hskswap", reason="run contracts/scripts/hskswap.js on the local node first"),
]

from wonway.agent import FxAgent  # noqa: E402
from wonway.ports import VenueError  # noqa: E402
from wonway.rates import RateFeed, StaticRateProvider  # noqa: E402

USD = 10**6
OWNER_KEY = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"
SELLER_KEY = "0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d"


@pytest.fixture(scope="module")
def world():
    from wonway.onchain import connect

    onchain = connect(RPC, DEPLOYMENT, OWNER_KEY, SELLER_KEY)
    provider = StaticRateProvider(1400)
    agent = FxAgent(RateFeed([provider], cache_ttl_s=0), onchain.venue, onchain.desk, onchain.registry)
    return onchain, provider, agent


def test_venue_reads_the_hskswap_pool(world):
    from wonway.onchain import OnchainV3Venue

    onchain, _, agent = world
    assert isinstance(onchain.venue, OnchainV3Venue)
    assert onchain.venue.address == onchain.deployment["contracts"]["HSKSwapPool"]
    assert onchain.venue.fee == 500 and onchain.venue.state().fee_bps == 5
    snap = agent.snapshot(time.time())
    assert snap["pool_rate"] == pytest.approx(1400, rel=1e-6)


def test_quote_matches_what_the_desk_receives(world):
    onchain, _, _ = world
    amount_in = 1_000 * USD
    quote = onchain.venue.quote(True, amount_in)
    krw = onchain.desk._krw
    before = krw.functions.balanceOf(onchain.desk.address).call()
    floor = onchain.desk._desk.functions.guardFloor(True, amount_in).call()
    onchain.desk.swap(True, amount_in, floor, time.time())
    assert krw.functions.balanceOf(onchain.desk.address).call() - before == quote


def test_router_rejection_is_a_venue_error(world):
    onchain, _, _ = world
    amount_in = 1_000 * USD
    too_much = onchain.venue.quote(True, amount_in) + 1
    with pytest.raises(VenueError, match="Too little received"):
        onchain.desk.swap(True, amount_in, too_much, time.time())


def test_agent_captures_the_spread_on_hskswap(world):
    onchain, provider, agent = world
    provider.set(1380)  # the HSKSwap pool still pays ~1,400 KRW per USD
    nav_before = onchain.desk.nav_usd()
    rate_before = agent.snapshot(time.time())["pool_rate"]

    entry = agent.tick(time.time())
    assert entry["kind"] == "trade" and entry["side"] == "buy_krw"
    assert entry["profit_usd"] > 0
    assert onchain.desk.nav_usd() > nav_before
    assert agent.snapshot(time.time())["pool_rate"] < rate_before  # pushed toward the reference
    assert onchain.tx_log[-1]["fn"] == "swap"


def test_chain_runtime_reports_the_venue(world):
    from wonway.runtime import build_chain

    env = {"WONWAY_RPC": RPC, "WONWAY_DEPLOYMENT": str(DEPLOYMENT),
           "WONWAY_OPERATOR_KEY": OWNER_KEY, "WONWAY_SELLER_KEY": SELLER_KEY}
    rt = build_chain(env, providers=[StaticRateProvider(1380)])
    chain = rt.state()["chain"]
    assert chain["venue"] == "HSKSwap V3 pool, fee 0.05%"
    assert chain["contracts"]["HSKSwapPool"] == rt.deployment["hskswap"]["pool"]
