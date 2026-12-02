from dataclasses import replace
from types import SimpleNamespace

import pytest

from wonway.agent import AgentConfig, FxAgent
from wonway.fxmath import to_rate_e18
from wonway.rates import RateFeed, StaticRateProvider
from wonway.risk import RiskLimits
from wonway.settlement import (
    HSP_TOOLS,
    BuyerAgent,
    BuyerPolicy,
    HspError,
    HspMcpClient,
    MockHsp,
    PaymentTerms,
    SellerAgent,
    SettlementOrchestrator,
    sha256_hex,
)
from wonway.sim import SimDesk, SimRegistry, SimVenue

USD = 10**6
KRW = 10**18
NOW = 1_800_000_000.0
SELLER_WALLET = "0xSeller"
BUYER_WALLET = "0xBuyer"
DESK_USD_ACCOUNT = "0xDeskUsd"


class StepClock:
    """Deterministic clock: every read advances time by `step` seconds."""

    def __init__(self, start=NOW, step=0.5):
        self.now = start
        self.step = step

    def __call__(self):
        self.now += self.step
        return self.now


def make_world(buyer_balance=50_000, max_payment=25_000, config=None):
    venue = SimVenue(1_000_000 * USD, 1_400_000_000 * KRW)
    registry = SimRegistry()
    feed = RateFeed([StaticRateProvider(1400)], cache_ttl_s=0)
    limits = RiskLimits(per_trade_cap_usd=10_000 * USD, daily_cap_usd=200_000 * USD)
    desk = SimDesk(venue, registry, limits, to_rate_e18(1400), NOW, usd=100_000 * USD, krw=140_000_000 * KRW)
    agent = FxAgent(feed, venue, desk, registry, config=config)
    hsp = MockHsp({BUYER_WALLET: buyer_balance * USD})
    seller = SellerAgent("Hanbit Cosmetics", SELLER_WALLET, DESK_USD_ACCOUNT, registry)
    buyer = BuyerAgent("Harbour Trading HK", BUYER_WALLET, BuyerPolicy(max_payment_usd=max_payment * USD))
    clock = StepClock()
    orchestrator = SettlementOrchestrator(registry, hsp, agent, clock)
    return SimpleNamespace(venue=venue, registry=registry, desk=desk, agent=agent, hsp=hsp, seller=seller,
                           buyer=buyer, clock=clock, orchestrator=orchestrator)


# --------------------------------------------------------------------------- terms


def test_terms_hash_is_deterministic_and_covers_every_field():
    terms = PaymentTerms("INV-1", "Seller", SELLER_WALLET, DESK_USD_ACCOUNT, 20_000 * USD, NOW + 3600, 1, "Skincare")
    assert terms.terms_hash() == replace(terms).terms_hash()
    assert terms.terms_hash().startswith("0x") and len(terms.terms_hash()) == 66
    for change in (dict(usd_amount=20_001 * USD), dict(payee="0xEvil"), dict(pay_to="0xEvil"),
                   dict(expiry=NOW + 3601), dict(nonce=2), dict(invoice_no="INV-2"), dict(description="x")):
        assert replace(terms, **change).terms_hash() != terms.terms_hash()


def test_seller_agent_anchors_its_terms_on_chain():
    world = make_world()
    terms, invoice_id = world.seller.issue_terms("INV-1", 20_000 * USD, NOW, description="K-beauty order")
    record = world.registry.get(invoice_id)
    assert world.registry.status(invoice_id) == "open"
    assert record.terms_hash == terms.terms_hash()
    assert (record.payee, record.usd_amount, record.expiry) == (SELLER_WALLET, 20_000 * USD, NOW + 3600)

    second, second_id = world.seller.issue_terms("INV-2", 5_000 * USD, NOW)
    assert second.nonce == terms.nonce + 1 and second_id != invoice_id


# --------------------------------------------------------------------------- buyer review


def test_buyer_accepts_terms_that_match_the_chain():
    world = make_world()
    terms, invoice_id = world.seller.issue_terms("INV-1", 20_000 * USD, NOW)
    assert world.buyer.review(terms, invoice_id, world.registry, NOW + 1) == []


@pytest.mark.parametrize(
    "tamper,expected",
    [
        (dict(usd_amount=2_000 * USD), "amount differs from the on-chain record"),
        (dict(payee="0xAttacker"), "payee differs from the on-chain record"),
        (dict(pay_to="0xAttacker"), "terms do not match the hash registered on-chain"),
        (dict(currency="EUR"), "unsupported currency EUR"),
    ],
)
def test_buyer_detects_terms_altered_after_registration(tamper, expected):
    world = make_world()
    terms, invoice_id = world.seller.issue_terms("INV-1", 20_000 * USD, NOW)
    problems = world.buyer.review(replace(terms, **tamper), invoice_id, world.registry, NOW + 1)
    assert expected in problems
    assert "terms do not match the hash registered on-chain" in problems


def test_buyer_applies_its_own_policy():
    world = make_world(max_payment=10_000)
    terms, invoice_id = world.seller.issue_terms("INV-1", 20_000 * USD, NOW, ttl_s=60)
    assert world.buyer.review(terms, invoice_id, world.registry, NOW + 1) == ["amount exceeds the buyer's payment limit"]

    world.buyer.policy = BuyerPolicy(max_payment_usd=50_000 * USD, allowed_payees=frozenset({"0xSomeoneElse"}))
    assert world.buyer.review(terms, invoice_id, world.registry, NOW + 1) == ["payee is not on the buyer's allowlist"]

    world.buyer.policy = BuyerPolicy(max_payment_usd=50_000 * USD)
    assert world.buyer.review(terms, invoice_id, world.registry, NOW + 60) == ["terms have expired"]
    assert world.buyer.review(terms, "0xunknown", world.registry, NOW + 1) == ["invoice is not registered on-chain"]

    world.registry.cancel(invoice_id, SELLER_WALLET)
    assert "invoice is cancelled, not open" in world.buyer.review(terms, invoice_id, world.registry, NOW + 1)


def test_cart_mandate_follows_the_hsp_guide():
    world = make_world()
    terms, _ = world.seller.issue_terms("INV-1", 20_000 * USD, NOW, description="K-beauty order")
    mandate = world.buyer.build_cart_mandate(terms, world.hsp.get_chain_config())
    contents = mandate["contents"]
    request = contents["payment_request"]

    assert "merchant_authorization" not in mandate
    assert contents["id"] == terms.terms_hash()
    assert contents["user_cart_confirmation_required"] is True
    assert contents["cart_expiry"] == "2027-01-15T09:00:00Z"
    assert request["details"]["total"]["amount"] == {"currency": "USD", "value": "20000.00"}
    # details.id becomes HSP's payment_request_id, unique per merchant
    assert request["details"]["id"] == "INV-1-" + terms.terms_hash()[2:12]
    method = request["method_data"][0]
    # the live create_order schema takes the x402 URL as a string
    assert method["supported_methods"] == "https://www.x402.org/"
    assert method["data"]["x402Version"] == 2
    # network and token come from HSP's chain configuration, not from constants in our code
    token = world.hsp.get_chain_config()["networks"][0]["tokens"][0]
    assert method["data"]["contract_address"] == token["address"]
    assert method["data"]["coin"] == "USDC"

    with pytest.raises(HspError, match="no payable token"):
        world.buyer.build_cart_mandate(terms, {"networks": [{"network": "x", "tokens": []}]})


# --------------------------------------------------------------------------- end to end


def test_invoice_is_settled_end_to_end():
    world = make_world()
    terms, invoice_id = world.seller.issue_terms("INV-1", 20_000 * USD, NOW, description="K-beauty order")

    receipt = world.orchestrator.settle(terms, invoice_id, world.buyer)

    assert receipt.status == "settled" and receipt.problems == []
    assert world.registry.status(invoice_id) == "settled"
    # USD moved buyer -> desk account through the gateway
    assert world.hsp.balances[BUYER_WALLET] == 30_000 * USD
    assert world.hsp.balances[DESK_USD_ACCOUNT] == 20_000 * USD
    # KRW reached the seller at the reference rate minus the 20 bps desk spread
    assert world.desk.payouts[SELLER_WALLET] == 27_944_000 * KRW
    assert receipt.krw_delivered == 27_944_000
    assert receipt.effective_rate == 1397.2
    assert receipt.cost_bps == 20
    # the payment is anchored on-chain under a one-time reference
    record = world.registry.get(invoice_id)
    assert record.payment_ref == receipt.payment_ref == sha256_hex(f"hsp:{receipt.payment_id}")
    assert record.payer == BUYER_WALLET
    # every step is timed
    assert [step for step, _ in receipt.timeline] == [
        "terms_reviewed", "order_created", "payment_settled", "payment_attested", "krw_delivered",
    ]
    times = [t for _, t in receipt.timeline]
    assert times == sorted(times) and receipt.elapsed_s >= times[-1] > 0
    assert world.agent.journal.of_kind("settlement")[-1]["status"] == "settled"


def test_rejected_terms_move_no_money():
    world = make_world()
    terms, invoice_id = world.seller.issue_terms("INV-1", 20_000 * USD, NOW)
    forged = replace(terms, pay_to="0xAttacker")

    receipt = world.orchestrator.settle(forged, invoice_id, world.buyer)

    assert receipt.status == "rejected"
    assert "terms do not match the hash registered on-chain" in receipt.problems
    assert world.hsp.orders == {} and world.hsp.balances == {BUYER_WALLET: 50_000 * USD}
    assert world.registry.status(invoice_id) == "open"
    assert SELLER_WALLET not in world.desk.payouts


def test_failed_payment_is_not_attested():
    world = make_world(buyer_balance=5_000)
    terms, invoice_id = world.seller.issue_terms("INV-1", 20_000 * USD, NOW)

    receipt = world.orchestrator.settle(terms, invoice_id, world.buyer)

    assert receipt.status == "payment_failed"
    assert receipt.problems == ["insufficient balance"]
    assert world.registry.status(invoice_id) == "open"
    assert world.hsp.balances[BUYER_WALLET] == 5_000 * USD
    assert world.desk.payouts == {}


def test_partial_delivery_is_reported_honestly():
    world = make_world()
    world.desk.set_limits(per_trade_cap_usd=8_000 * USD, daily_cap_usd=8_000 * USD)
    terms, invoice_id = world.seller.issue_terms("INV-1", 20_000 * USD, NOW)

    receipt = world.orchestrator.settle(terms, invoice_id, world.buyer)

    assert receipt.status == "partially_settled"
    assert receipt.problems == ["daily cap reached"]
    assert world.registry.status(invoice_id) == "paid"
    assert world.registry.remaining_usd(invoice_id) == 12_000 * USD
    assert receipt.krw_delivered == 8_000 * 1400 * 0.998


def test_settlement_works_through_the_venue_route_too():
    world = make_world(config=AgentConfig(prefer_internal_fill=False))
    terms, invoice_id = world.seller.issue_terms("INV-1", 5_000 * USD, NOW)
    receipt = world.orchestrator.settle(terms, invoice_id, world.buyer)
    assert receipt.status == "settled"
    assert 20 < receipt.cost_bps <= 100
    assert all(s["route"] == "venue" for s in receipt.conversion.slices)


# --------------------------------------------------------------------------- HSP adapters


def test_mock_hsp_enforces_gateway_rules():
    hsp = MockHsp({BUYER_WALLET: 100 * USD})
    mandate = {"contents": {"id": "c1", "payment_request": {"details": {"total": {"amount": {"currency": "USD", "value": "60.00"}}}}}}
    order = hsp.create_order("Team PJ", "0xPayee", mandate)
    assert order["amount_raw"] == 60 * USD and order["merchant_name"] == "Team PJ"

    payment = hsp.pay(order, BUYER_WALLET)
    assert payment["status"] == "success"
    assert hsp.query_payment(payment["payment_id"])["tx_hash"] == payment["tx_hash"]
    with pytest.raises(HspError, match="already paid"):
        hsp.pay(order, BUYER_WALLET)
    with pytest.raises(HspError, match="unknown order"):
        hsp.pay({"order_id": "nope"}, BUYER_WALLET)
    with pytest.raises(HspError, match="unknown payment"):
        hsp.query_payment("nope")

    eur = {"contents": {"id": "c2", "payment_request": {"details": {"total": {"amount": {"currency": "EUR", "value": "1"}}}}}}
    with pytest.raises(HspError, match="must be USD"):
        hsp.create_order("Team PJ", "0xPayee", eur)
    with pytest.raises(HspError, match="merchant_authorization"):
        hsp.create_order("Team PJ", "0xPayee", {**mandate, "merchant_authorization": "x"})


def test_hsp_mcp_client_maps_calls_to_the_published_tools():
    calls = []

    def call(name, arguments):
        calls.append((name, arguments))
        return '{"ok": true}' if name == "get_chain_config" else {"order_id": "o-1"}

    client = HspMcpClient(call, tool_names=list(HSP_TOOLS))
    assert client.get_chain_config() == {"ok": True}
    order = client.create_order("Team PJ", "0xPayee", {"contents": {}})
    assert order == {"order_id": "o-1", "merchant_name": "Team PJ", "pay_to": "0xPayee"}
    payment = client.query_payment("p-1")
    assert payment["payment_id"] == "p-1" and payment["status"] == "pending"
    assert calls == [
        ("get_chain_config", {}),
        ("create_order", {"merchant_name": "Team PJ", "pay_to": "0xPayee", "cart_mandate": {"contents": {}}}),
        ("query_payment", {"payment_request_id": "p-1", "expected_merchant_name": ""}),
    ]

    with pytest.raises(HspError, match="missing required tools: finalize_payment"):
        HspMcpClient(call, tool_names=[t for t in HSP_TOOLS if t != "finalize_payment"])
    with pytest.raises(HspError, match="no flow_id"):
        client.pay({"order_id": "o-1"}, BUYER_WALLET)
    with pytest.raises(HspError, match="non-JSON"):
        HspMcpClient(lambda n, a: "oops").get_chain_config()
    with pytest.raises(HspError, match="unexpected HSP response type"):
        HspMcpClient(lambda n, a: 42).get_chain_config()


def test_hsp_stand_in_ids_are_unique_across_restarts():
    """A restarted agent gets a fresh stand-in; its payment references must not collide with
    ones the on-chain registry has already consumed (PaymentRefUsed)."""
    mandate = {"contents": {"id": "c1", "payment_request": {"details": {"total": {"amount": {"currency": "USD", "value": "1.00"}}}}}}
    ids = set()
    for _ in range(3):  # three "restarts"
        hsp = MockHsp({BUYER_WALLET: 100 * USD})
        order = hsp.create_order("Team PJ", "0xPayee", mandate)
        payment = hsp.pay(order, BUYER_WALLET)
        assert payment["status"] == "success"
        ids.add((order["order_id"], payment["payment_id"]))
    assert len(ids) == 3
