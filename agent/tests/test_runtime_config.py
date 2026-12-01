"""Chain-mode configuration: .env parsing, deployment lookup and explorer links."""

import pytest

from wonway.runtime import REPO_ROOT, build_chain, build_sim, read_dotenv, receipt_dict, resolve_deployment


def test_read_dotenv_handles_comments_quotes_and_export(tmp_path):
    env = tmp_path / ".env"
    env.write_text(
        "# comment\n"
        "\n"
        "DEPLOYER_PRIVATE_KEY=0xabc\n"
        "export WONWAY_RPC=https://testnet.hsk.xyz\n"
        'WONWAY_EXPLORER="https://example.org/x"\n'
        "INITIAL_RATE=1400  # KRW per USD\n"
        "# WONWAY_SELLER_KEY=0xdef\n"
        "EMPTY=\n"
        "not a pair\n",
        encoding="utf-8",
    )
    assert read_dotenv(env) == {
        "DEPLOYER_PRIVATE_KEY": "0xabc",
        "WONWAY_RPC": "https://testnet.hsk.xyz",
        "WONWAY_EXPLORER": "https://example.org/x",
        "INITIAL_RATE": "1400",
        "EMPTY": "",
    }
    assert read_dotenv(tmp_path / "missing.env") == {}


def test_deployment_is_found_from_any_working_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert resolve_deployment(None) == REPO_ROOT / "deployments" / "133.json"
    assert resolve_deployment("deployments/133.json") == REPO_ROOT / "deployments" / "133.json"
    local = tmp_path / "mine.json"
    local.write_text("{}")
    assert resolve_deployment("mine.json") == tmp_path / "mine.json"
    assert resolve_deployment(str(local)) == local
    with pytest.raises(FileNotFoundError, match="deploy:testnet"):
        resolve_deployment("deployments/999.json")


def test_chain_mode_needs_a_key():
    with pytest.raises(RuntimeError, match="DEPLOYER_PRIVATE_KEY"):
        build_chain({})


def test_explorer_links_follow_the_official_explorers():
    pytest.importorskip("web3")
    from wonway.onchain import explorer_url

    assert explorer_url(133) == "https://testnet-explorer.hskchain.net"
    assert explorer_url(177) == "https://hsk.blockscout.com"
    assert explorer_url(31337) == ""
    assert explorer_url(133, "https://my.explorer/") == "https://my.explorer"


def test_sim_mode_has_no_chain_section_and_no_transactions():
    rt = build_sim()
    receipt = rt.new_invoice(5_000)
    assert receipt.status == "settled" and receipt.txs == [] and receipt_dict(receipt)["txs"] == []
    state = rt.state()
    assert state["chain"] is None
    assert state["hsp_usd_received"] == 5_000  # the USD leg arrives via HSP, outside the desk
