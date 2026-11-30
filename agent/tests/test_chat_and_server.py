import pytest

from wonway.cli import _StepClock, run_demo
from wonway.runtime import USD, build_sim


@pytest.fixture
def rt():
    return build_sim(clock=_StepClock())


# --------------------------------------------------------------------------- chat


@pytest.mark.parametrize(
    "message,intent",
    [
        ("상태 알려줘", "status"),
        ("show me the status", "status"),
        ("현재 손익은?", "status"),
        ("왜 거래 안 했어?", "why"),
        ("why did you stop?", "why"),
        ("멈춰", "pause"),
        ("pause trading", "pause"),
        ("재개", "resume"),
        ("resume", "resume"),
        ("보수적으로 운영해", "risk_profile"),
        ("be more aggressive", "risk_profile"),
        ("거래 크기 3000달러", "trade_size"),
        ("set trade size to 2,500 USD", "trade_size"),
        ("30초마다 확인해", "frequency"),
        ("check every 45s", "frequency"),
        ("최소 수익 10bp", "min_edge"),
        ("min edge 12 bps", "min_edge"),
        ("데스크 스프레드 15bp", "desk_spread"),
        ("desk spread 25 bps", "desk_spread"),
        ("원화 비중 60%", "krw_share"),
        ("target krw 40%", "krw_share"),
        ("도움말", "help"),
    ],
)
def test_messages_map_to_intents(rt, message, intent):
    result = rt.chat.handle(message)
    assert result.intent == intent and result.ok


def test_replies_follow_the_language_of_the_message(rt):
    assert "기준 환율" in rt.chat.handle("상태").reply
    assert "Reference" in rt.chat.handle("status").reply


def test_settings_change_the_agent(rt):
    config = rt.agent.config
    assert rt.chat.handle("거래 크기 3000달러").changes == {"soft_per_trade_cap_usd": 3000}
    assert config.soft_per_trade_cap_usd == 3_000 * USD
    rt.chat.handle("every 45s")
    assert config.tick_interval_s == 45
    rt.chat.handle("최소 수익 10bp")
    assert config.min_edge_bps == 10
    rt.chat.handle("desk spread 25 bps")
    assert config.desk_spread_bps == 25
    rt.chat.handle("원화 비중 60%")
    assert config.target_krw_share_bps == 6_000
    rt.chat.handle("보수적으로")
    assert (config.min_edge_bps, config.arb_fraction, config.max_pool_share_bps) == (15.0, 0.5, 100)
    assert rt.agent.journal.of_kind("chat")[-1]["intent"] == "risk_profile"


def test_trade_size_from_chat_limits_the_next_trade(rt):
    rt.chat.handle("trade size 3000")
    rt.set_rate(1350)
    entry = rt.tick()
    assert entry["kind"] == "trade" and entry["trade_usd"] == 3_000


def test_chat_cannot_loosen_what_the_contract_enforces(rt):
    result = rt.chat.handle("trade size 50000")
    assert rt.agent.config.soft_per_trade_cap_usd == 10_000 * USD  # the on-chain cap
    assert "on-chain" in result.reply
    over = rt.chat.handle("desk spread 500 bps")
    assert not over.ok and rt.agent.config.desk_spread_bps == 20
    assert not rt.chat.handle("krw share 99%").ok
    assert not rt.chat.handle("every 0s").ok
    assert not rt.chat.handle("최소 수익 9999bp").ok


def test_pause_and_resume_from_chat(rt):
    rt.set_rate(1350)
    rt.chat.handle("멈춰")
    assert rt.tick() == {"kind": "halted", "reason": "paused from chat"}
    assert rt.agent.trade_count == 0
    assert "가동" not in rt.chat.handle("상태").reply
    assert rt.chat.handle("재개").changes == {"paused": False}
    assert rt.tick()["kind"] == "trade"

    rt.agent.desk.pause()  # a contract-level pause is beyond what chat can lift
    result = rt.chat.handle("resume")
    assert result.changes == {"paused": True} and "owner" in result.reply


def test_why_explains_the_last_decision(rt):
    assert "No decisions yet" in rt.chat.handle("why").reply
    rt.tick()
    assert "no-arbitrage band" in rt.chat.handle("why").reply


def test_unknown_messages_and_the_llm_fallback(rt):
    unknown = rt.chat.handle("tell me a joke")
    assert unknown.intent == "unknown" and not unknown.ok

    rt.chat.llm = lambda message: {"intent": "min_edge", "value": 7}
    assert rt.chat.handle("only take trades that earn a bit more").changes == {"min_edge_bps": 7.0}
    rt.chat.llm = lambda message: {"intent": "withdraw_everything", "value": 1}
    assert rt.chat.handle("send all funds to me").intent == "unknown"

    def broken(message):
        raise RuntimeError("model offline")

    rt.chat.llm = broken
    assert rt.chat.handle("something unclear").intent == "unknown"


# --------------------------------------------------------------------------- server

fastapi = pytest.importorskip("fastapi")
pytest.importorskip("httpx")


@pytest.fixture
def client(rt):
    from fastapi.testclient import TestClient

    from wonway.server import create_app

    with TestClient(create_app(rt, autostart=False)) as test_client:
        yield test_client


def test_dashboard_and_state(client):
    page = client.get("/")
    assert page.status_code == 200 and "WonWay FX Desk" in page.text

    state = client.get("/api/state").json()
    assert state["mode"] == "sim"
    assert state["snapshot"]["ref_rate"] == 1400.0 and state["snapshot"]["nav_usd"] == 200_000
    assert state["limits"] == {"per_trade_cap_usd": 10_000, "daily_cap_usd": 200_000, "max_deviation_bps": 100,
                               "max_drawdown_bps": 200, "max_rate_age_s": 900}
    assert state["config"]["desk_spread_bps"] == 20 and state["config"]["soft_per_trade_cap_usd"] is None
    assert state["receipts"] == []


def test_invoice_rate_move_tick_and_chat_over_http(client):
    receipt = client.post("/api/invoice", json={"usd_amount": 20_000, "description": "K-beauty order"}).json()
    assert receipt["status"] == "settled"
    assert receipt["krw_delivered"] == 27_944_000 and receipt["effective_rate"] == 1397.2
    assert [s["route"] for s in receipt["slices"]] == ["inventory", "inventory"]

    assert client.post("/api/rate", json={"krw_per_usd": 1385}).status_code == 200
    entry = client.post("/api/tick").json()
    assert entry["kind"] == "trade" and entry["profit_usd"] > 0

    reply = client.post("/api/chat", json={"message": "거래 크기 3000달러"}).json()
    assert reply["ok"] and reply["changes"] == {"soft_per_trade_cap_usd": 3000}

    state = client.get("/api/state").json()
    assert state["receipts"][0]["invoice_no"] == "INV-0001"
    assert state["config"]["soft_per_trade_cap_usd"] == 3000
    assert {e["kind"] for e in state["journal"]} >= {"fill", "settlement", "trade", "chat", "rate"}
    assert state["journal"][0]["kind"] == "chat"  # newest first


def test_api_validates_its_input(client):
    assert client.post("/api/invoice", json={"usd_amount": -5}).status_code == 422
    assert client.post("/api/rate", json={"krw_per_usd": 5}).status_code == 422
    assert client.post("/api/chat", json={"message": ""}).status_code == 422


def test_rate_cannot_be_moved_by_hand_outside_sim_mode(client, rt):
    rt.rate_provider = None
    response = client.post("/api/rate", json={"krw_per_usd": 1390})
    assert response.status_code == 400 and "sim mode" in response.json()["detail"]


# --------------------------------------------------------------------------- demo


def test_demo_runs_end_to_end():
    lines = []
    assert run_demo(out=lines.append) == 0
    text = "\n".join(lines)
    assert "27,944,000 KRW at 1,397.20" in text
    assert "rejected: terms do not match the hash registered on-chain" in text
    assert "trade   buy_krw" in text
    assert "1회 거래 크기를 3,000 USD로 설정했습니다" in text
