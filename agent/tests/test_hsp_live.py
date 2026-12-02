"""The live HSP flow against a fake gateway that follows the QA server's published tool schemas
(get_chain_config, create_order, get_order, prepare_payment, finalize_payment, submit_payment,
query_payment), captured from mcp-qa.hashkeymerchant.com once our IP was allowlisted."""

import json

import pytest

from wonway.agent import FxAgent
from wonway.fxmath import to_rate_e18
from wonway.rates import RateFeed, StaticRateProvider
from wonway.risk import RiskLimits
from wonway.settlement import (
    HSP_TOOLS,
    BuyerAgent,
    BuyerPolicy,
    HspError,
    HspMcpClient,
    SellerAgent,
    SettlementOrchestrator,
    _payment_target,
)
from wonway.sim import SimDesk, SimRegistry, SimVenue

eth_account = pytest.importorskip("eth_account")
from eth_account import Account  # noqa: E402
from eth_account.messages import encode_typed_data  # noqa: E402

from wonway.hsp_live import normalize_typed_data, typed_data_signer  # noqa: E402

USD = 10**6
KRW = 10**18
NOW = 1_800_000_000.0
SEPOLIA_USDC = "0x1c7D4B196Cb0C7B01d743Fbc6116a902379C7238"
PAYER_KEY = "0x" + "11" * 32
PAY_TO = "0x" + "ab" * 20
FEE_RAW = 1_250

CHAIN_CONFIG = {
    "networks": [
        {"chain_id": 11155111, "display_name": "Ethereum Sepolia", "is_testnet": True, "name": "sepolia"},
        {"chain_id": 133, "display_name": "HashKey Chain Testnet", "is_testnet": True, "name": "hashkey-testnet"},
    ],
    "tokens": [
        {"address": "0xff5588b3b38dff1b4b49bfdcbf985e84d8751a0e", "chain_id": 11155111, "decimals": 6,
         "is_stablecoin": True, "payment_protocol": "permit2", "symbol": "USDT"},
        {"address": "0x31bdac8e4b897e470b70ebe286f94245baa793c2", "chain_id": 11155111, "decimals": 18,
         "is_stablecoin": False, "payment_protocol": "permit2", "symbol": "HSK"},
        {"address": SEPOLIA_USDC, "chain_id": 11155111, "decimals": 6, "is_stablecoin": True,
         "payment_protocol": "eip3009", "symbol": "USDC", "version": "2"},
        {"address": "0x56dc763551F106c9EA80CCA0521f7a7Bca79eC9E", "chain_id": 11155111, "decimals": 6,
         "is_stablecoin": True, "payment_protocol": "eip3009", "symbol": "USDC1", "version": "2"},
    ],
}


class FakeGateway:
    """Enforces the rules the live tool descriptions state."""

    def __init__(self, statuses=("payment-submitted", "payment-processing", "payment-included"), merchant=None):
        self.calls = []
        self.orders = {}
        self.read_before_sign = set()
        self.statuses = list(statuses)
        self.request_ids = set()
        self.merchant = merchant
        self.submitted = None

    def __call__(self, name, arguments):
        self.calls.append(name)
        return json.dumps(getattr(self, name)(**arguments))  # the server answers with JSON text

    def get_chain_config(self):
        return CHAIN_CONFIG

    def create_order(self, merchant_name, pay_to, cart_mandate):
        assert "merchant_authorization" not in cart_mandate
        contents = cart_mandate["contents"]
        request = contents["payment_request"]
        assert request["details"]["total"]["amount"]["currency"] == "USD"
        method = request["method_data"][0]
        assert method["supported_methods"] == "https://www.x402.org/"
        assert method["data"]["x402Version"] == 2
        request_id = request["details"]["id"]
        assert request_id not in self.request_ids, "payment_request_id must be unique per merchant"
        self.request_ids.add(request_id)
        flow_id = f"flow-{len(self.orders) + 1}"
        data = {**method["data"], "pay_to": pay_to}  # the server writes pay_to into every method
        value = request["details"]["total"]["amount"]["value"]
        self.orders[flow_id] = {"merchant": merchant_name, "data": data, "request_id": request_id,
                                "amount_raw": round(float(value) * USD)}
        return {"flow_id": flow_id, "payment_request_id": request_id, "payment_url": f"https://pay/{flow_id}"}

    def get_order(self, flow_id):
        self.read_before_sign.add(flow_id)
        order = self.orders[flow_id]
        return {"flow_id": flow_id, "payment_request_id": order["request_id"],
                "method_data": [{"supported_methods": "https://www.x402.org/", "data": order["data"]}]}

    def prepare_payment(self, flow_id, payer, protocol):
        assert flow_id in self.read_before_sign, "get_order must come before signing"
        order = self.orders[flow_id]
        assert protocol == "eip3009"
        assert payer.lower() != order["data"]["pay_to"].lower()
        total = order["amount_raw"] + FEE_RAW
        order.update(payer=payer, total=total)
        eip712 = {
            "types": {
                "EIP712Domain": [{"name": "name", "type": "string"}, {"name": "version", "type": "string"},
                                 {"name": "chainId", "type": "uint256"},
                                 {"name": "verifyingContract", "type": "address"}],
                "TransferWithAuthorization": [
                    {"name": "from", "type": "address"}, {"name": "to", "type": "address"},
                    {"name": "value", "type": "uint256"}, {"name": "validAfter", "type": "uint256"},
                    {"name": "validBefore", "type": "uint256"}, {"name": "nonce", "type": "bytes32"},
                ],
            },
            "primaryType": "TransferWithAuthorization",
            "domain": {"name": "USDC", "version": "2", "chainId": "11155111",
                       "verifyingContract": order["data"]["contract_address"]},
            "message": {"from": payer, "to": order["data"]["pay_to"], "value": str(total), "validAfter": "0",
                        "validBefore": "1900000000", "nonce": "0x" + "07" * 32},
        }
        order["eip712"] = eip712
        return {"eip712": eip712, "cart_hash": "cafe", "token_total_raw": str(total),
                "quote_expires_at": "2027-01-15T09:05:00Z", "payment_payload": {"x402Version": 2},
                "payment_mandate_contents": {"payment_mandate_id": order["request_id"]}}

    def finalize_payment(self, signature, payment_payload, payment_mandate_contents, cart_hash):
        order = next(o for o in self.orders.values() if o["request_id"] == payment_mandate_contents["payment_mandate_id"])
        signable = encode_typed_data(full_message=normalize_typed_data(order["eip712"]))
        assert Account.recover_message(signable, signature=signature) == order["payer"]
        return {"payment_mandate_json": {"payment_mandate": {"payment_mandate_contents": payment_mandate_contents,
                                                             "user_authorization": "jwt"}}}

    def submit_payment(self, payment_mandate_json):
        assert isinstance(payment_mandate_json, str)
        self.submitted = json.loads(payment_mandate_json)
        return {"accepted": True}

    def estimate_fee(self, **_):
        raise AssertionError("prepare_payment locks the quote; estimate_fee is not needed")

    def query_payment(self, expected_merchant_name, payment_request_id=None, flow_id=None):
        order = next(o for o in self.orders.values() if o["request_id"] == payment_request_id)
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        if self.submitted is None:
            status = "payment-required"
        return {"status": status, "attribution_verified": expected_merchant_name == (self.merchant or order["merchant"]),
                "tx_hash": "0x" + "5e" * 32}


def make_client(gateway, confirm=lambda summary: True, **kwargs):
    payer, sign = typed_data_signer(PAYER_KEY)
    seen = {}

    def confirming(summary):
        seen.update(summary)
        return confirm(summary)

    client = HspMcpClient(gateway, list(HSP_TOOLS), signer=sign, confirm=confirming,
                          prefer={"chain_id": 11155111, "address": SEPOLIA_USDC},
                          poll_s=0, sleep=lambda s: None, **kwargs)
    return client, payer, seen


def mandate_for(amount_usd="5.00", request_id="INV-1-abc"):
    return {"contents": {"id": "0xterms", "cart_expiry": "2027-01-15T09:00:00Z", "payment_request": {
        "method_data": [{"supported_methods": "https://www.x402.org/",
                         "data": {"x402Version": 2, **_payment_target(CHAIN_CONFIG,
                                                                     {"chain_id": 11155111, "address": SEPOLIA_USDC})}}],
        "details": {"id": request_id, "total": {"label": "Total", "amount": {"currency": "USD", "value": amount_usd}}},
    }}}


def test_live_chain_config_selects_the_token_the_payer_holds():
    preferred = _payment_target(CHAIN_CONFIG, {"chain_id": 11155111, "address": SEPOLIA_USDC.lower()})
    assert preferred == {"network": "sepolia", "chain_id": 11155111, "contract_address": SEPOLIA_USDC, "coin": "USDC"}
    # without a preference: the first enabled EIP-3009 stablecoin; permit2 tokens and non-stablecoins are skipped
    assert _payment_target(CHAIN_CONFIG)["coin"] == "USDC"
    with pytest.raises(HspError, match="matching the configured token"):
        _payment_target(CHAIN_CONFIG, {"chain_id": 11155111, "address": "0xff5588b3b38dff1b4b49bfdcbf985e84d8751a0e"})
    with pytest.raises(HspError, match="matching the configured token"):
        _payment_target(CHAIN_CONFIG, {"chain_id": 133, "address": SEPOLIA_USDC})


def test_live_payment_signs_only_what_hsp_prepared():
    gateway = FakeGateway()
    client, payer, seen = make_client(gateway, settle_at="payment-included")
    client.get_chain_config()
    order = client.create_order("Team PJ", PAY_TO, mandate_for())
    payment = client.pay(order, payer)

    assert payment["status"] == "success" and payment["hsp_status"] == "payment-included"
    assert payment["payment_id"] == "INV-1-abc" and payment["tx_hash"] == "0x" + "5e" * 32
    # the operator saw the recipient, the payer and the exact amount before anything was signed
    assert seen["pay_to"] == PAY_TO and seen["payer"] == payer and seen["merchant_name"] == "Team PJ"
    assert seen["token_total_raw"] == str(5 * USD + FEE_RAW) and seen["coin"] == "USDC"
    assert gateway.calls[:7] == ["get_chain_config", "create_order", "get_order", "prepare_payment",
                                 "finalize_payment", "submit_payment", "query_payment"]
    assert gateway.submitted["payment_mandate"]["user_authorization"] == "jwt"


def test_unconfirmed_payment_is_never_signed_or_submitted():
    gateway = FakeGateway()
    client, payer, _ = make_client(gateway, confirm=lambda summary: False)
    order = client.create_order("Team PJ", PAY_TO, mandate_for())
    with pytest.raises(HspError, match="not confirmed"):
        client.pay(order, payer)
    assert "finalize_payment" not in gateway.calls and "submit_payment" not in gateway.calls


@pytest.mark.parametrize("statuses, merchant, reason", [
    (("payment-failed",), None, "payment-failed"),
    (("payment-included",), "Someone Else", "could not attribute"),
])
def test_failed_or_misattributed_payment_is_not_success(statuses, merchant, reason):
    gateway = FakeGateway(statuses=statuses, merchant=merchant)
    client, payer, _ = make_client(gateway, settle_at="payment-included")
    payment = client.pay(client.create_order("Team PJ", PAY_TO, mandate_for()), payer)
    assert payment["status"] == "failed" and reason in payment["reason"]


def test_waiting_for_hsp_times_out_instead_of_hanging():
    gateway = FakeGateway(statuses=("payment-processing",))
    ticks = iter(range(0, 10_000, 100))
    client, payer, _ = make_client(gateway, settle_at="payment-safe", timeout_s=300, clock=lambda: next(ticks))
    payment = client.pay(client.create_order("Team PJ", PAY_TO, mandate_for()), payer)
    assert payment["status"] == "failed" and "timed out" in payment["reason"]
    # included is not enough when the operator asked for safe confirmations
    gateway = FakeGateway(statuses=("payment-included",))
    ticks = iter(range(0, 10_000, 100))
    client, payer, _ = make_client(gateway, settle_at="payment-safe", timeout_s=300, clock=lambda: next(ticks))
    assert client.pay(client.create_order("Team PJ", PAY_TO, mandate_for()), payer)["status"] == "failed"


def test_invoice_settles_end_to_end_through_the_live_client():
    venue = SimVenue(1_000_000 * USD, 1_400_000_000 * KRW)
    registry = SimRegistry()
    limits = RiskLimits(per_trade_cap_usd=10_000 * USD, daily_cap_usd=200_000 * USD)
    desk = SimDesk(venue, registry, limits, to_rate_e18(1400), NOW, usd=100_000 * USD, krw=140_000_000 * KRW)
    agent = FxAgent(RateFeed([StaticRateProvider(1400)], cache_ttl_s=0), venue, desk, registry)
    gateway = FakeGateway()
    client, payer, _ = make_client(gateway, settle_at="payment-included")
    clock = iter(NOW + i * 0.5 for i in range(10_000)).__next__
    orchestrator = SettlementOrchestrator(registry, client, agent, clock, merchant_name="Team PJ")
    seller = SellerAgent("Hanbit Cosmetics", "0xSeller", PAY_TO, registry)
    buyer = BuyerAgent("Harbour Trading HK", payer, BuyerPolicy(max_payment_usd=1_000 * USD))

    terms, invoice_id = seller.issue_terms("INV-7", 5 * USD, NOW, description="Sample order")
    receipt = orchestrator.settle(terms, invoice_id, buyer)

    assert receipt.status == "settled", receipt.problems
    assert receipt.payment_tx == "0x" + "5e" * 32
    assert registry.status(invoice_id) == "settled"
    assert [step for step, _ in receipt.timeline] == [
        "terms_reviewed", "order_created", "payment_settled", "payment_attested", "krw_delivered"]
    assert receipt.krw_delivered > 0
    # one HSP payment settles one invoice: the same terms cannot be paid twice
    with pytest.raises(AssertionError, match="unique per merchant"):
        client.create_order("Team PJ", PAY_TO, mandate_for(request_id=f"INV-7-{terms.terms_hash()[2:12]}"))


def test_typed_data_from_json_is_normalized_and_signed():
    payer, sign = typed_data_signer(PAYER_KEY)
    typed = FakeGateway().prepare_payment.__func__  # reuse the gateway's EIP-712 builder
    gateway = FakeGateway()
    gateway.orders["flow-1"] = {"data": {"pay_to": PAY_TO, "contract_address": SEPOLIA_USDC},
                                "request_id": "r", "amount_raw": USD}
    gateway.read_before_sign.add("flow-1")
    prepared = typed(gateway, "flow-1", payer, "eip3009")
    wrapped = {"eip712": json.dumps(prepared["eip712"])}  # nested and serialised, as some servers send it
    normalized = normalize_typed_data(wrapped)
    assert normalized["domain"]["chainId"] == 11155111
    assert normalized["message"]["value"] == USD + FEE_RAW
    assert normalized["message"]["nonce"] == bytes.fromhex("07" * 32)
    signature = sign(prepared["eip712"])
    assert signature.startswith("0x") and len(signature) == 132
    assert Account.recover_message(encode_typed_data(full_message=normalized), signature=signature) == payer


class FakeHttp:
    """Answers like the HSP QA server: SSE frames and an mcp-session-id header."""

    def __init__(self, blocked=False):
        self.requests = []
        self.blocked = blocked

    def post(self, url, data, headers, timeout):
        payload = json.loads(data)
        self.requests.append((payload.get("method"), headers.get("mcp-session-id")))
        if self.blocked:
            return SimpleResponse(403, "<title>Attention Required! | Cloudflare</title>", {})
        if "id" not in payload:
            return SimpleResponse(202, "", {})
        if payload["method"] == "initialize":
            result = {"serverInfo": {"name": "HSP Agentic Payment", "version": "0.1.0"}}
        elif payload["method"] == "tools/list":
            result = {"tools": [{"name": n, "description": "", "inputSchema": {}} for n in HSP_TOOLS]}
        elif payload["params"]["name"] == "get_chain_config":
            result = {"content": [{"type": "text", "text": json.dumps(CHAIN_CONFIG)}]}
        else:
            result = {"content": [{"type": "text", "text": "order not found"}], "isError": True}
        body = f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'id': payload['id'], 'result': result})}\n\n"
        return SimpleResponse(200, body, {"content-type": "text/event-stream", "mcp-session-id": "s-1"})


class SimpleResponse:
    def __init__(self, status_code, text, headers):
        self.status_code, self.text, self.headers = status_code, text, headers


def test_mcp_http_client_speaks_streamable_http():
    from wonway.hsp_mcp import McpError, McpHttpClient

    http = FakeHttp()
    client = McpHttpClient("https://mcp-qa.example/", http=http)
    assert [t["name"] for t in client.list_tools()] == list(HSP_TOOLS)
    assert client.call_tool("get_chain_config", {}) == CHAIN_CONFIG
    with pytest.raises(McpError, match="get_order failed: order not found"):
        client.call_tool("get_order", {"flow_id": "x"})
    # one initialize handshake, then every request carries the session id the server issued
    assert http.requests[:3] == [("initialize", None), ("notifications/initialized", "s-1"), ("tools/list", "s-1")]
    assert all(sid == "s-1" for _, sid in http.requests[1:])

    with pytest.raises(McpError, match="QA allowlist"):
        McpHttpClient("https://mcp-qa.example/", http=FakeHttp(blocked=True)).list_tools()
    # tool errors reach the settlement flow as payment failures, not crashes
    hsp = HspMcpClient(McpHttpClient("https://mcp-qa.example/", http=FakeHttp()).call_tool)
    with pytest.raises(HspError, match="order not found"):
        hsp.get_order({"flow_id": "x"})


def test_sse_parser_handles_line_separators_inside_json_and_multiline_data():
    from wonway.hsp_mcp import sse_messages

    text = "支付 说明 end"  # U+2028/U+2029 may appear raw inside JSON strings
    first = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"instructions": text}}, ensure_ascii=False)
    body = f"event: message\r\ndata: {first}\r\n\r\nevent: message\ndata: {{\"jsonrpc\": \"2.0\",\ndata: \"id\": 2}}\n\n"
    assert first.count(" ") == 1 and len(first.splitlines()) > 1  # what broke the first live run
    messages = sse_messages(body)
    assert messages[0]["result"]["instructions"] == text
    assert messages[1] == {"jsonrpc": "2.0", "id": 2}


def test_event_stream_is_decoded_as_utf8_whatever_requests_guesses():
    from wonway.hsp_mcp import McpHttpClient

    text = "本 MCP 服务名称：HSP Agentic Payment，仅允许 USD"  # 允 is E5 85 81 in UTF-8; 0x85 is a Latin-1 line break
    frame = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"instructions": text}}, ensure_ascii=False)
    raw = f"event: message\ndata: {frame}\n\n".encode("utf-8")

    class Latin1Response:  # what requests does for text/event-stream with no charset
        status_code = 200
        headers = {"content-type": "text/event-stream", "mcp-session-id": "s-1"}
        content = raw
        text = raw.decode("iso-8859-1")

    assert "\x85" in Latin1Response.text and len(Latin1Response.text.splitlines()) > 3  # what broke the live run

    class Http:
        def post(self, url, data, headers, timeout):
            return Latin1Response()

    client = McpHttpClient("https://mcp-qa.example/", http=Http())
    assert client._rpc("initialize", {})["instructions"] == text


def test_hsp_transaction_hash_is_read_from_tx_signature():
    """The live query_payment reply names the on-chain transaction `tx_signature`, nested under `payment`."""
    reply = {"status": "payment-included", "attribution_verified": True,
             "payment": {"status": "payment-included", "tx_signature": "0x719c", "payer_address": "0xB95e"}}
    client = HspMcpClient(lambda name, arguments: json.dumps(reply), settle_at="payment-included")
    payment = client.query_payment("INV-0001-40cc62729c")
    assert payment["status"] == "success" and payment["tx_hash"] == "0x719c"
