"""Command line entry point: `python -m wonway <command>`.

    demo        run the whole product in memory and print what happened (no chain, no network)
    serve       start the dashboard and API (sim by default, --mode chain for a deployment)
    hsp-probe   list the live HSP Agentic Payment tools and save their schemas
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


class _StepClock:
    def __init__(self, start: float = 1_800_000_000.0, step: float = 0.4) -> None:
        self.now, self.step = start, step

    def __call__(self) -> float:
        self.now += self.step
        return self.now


def run_demo(out=print) -> int:
    from .runtime import build_sim

    rt = build_sim(clock=_StepClock())
    snap = lambda: rt.agent.snapshot(rt.clock())  # noqa: E731
    line = lambda: out("-" * 78)  # noqa: E731

    out("WonWay demo (in-memory simulation: same formulas and limits as the contracts)")
    line()
    s = snap()
    out(f"Desk inventory   {s['usd_balance']:>12,.0f} USD  {s['krw_balance']:>16,.0f} KRW   NAV {s['nav_usd']:,.0f} USD")
    out(f"Reference rate   {s['ref_rate']:,.2f} KRW/USD     pool {s['pool_rate']:,.2f} ({s['deviation_bps']} bps)")

    line()
    out("1. A Korean exporter's agent invoices a Hong Kong buyer's agent for 20,000 USD")
    receipt = rt.new_invoice(20_000, "K-beauty order #1182")
    out(f"   status            {receipt.status}")
    out(f"   KRW delivered     {receipt.krw_delivered:,.0f} KRW at {receipt.effective_rate:,.2f} "
        f"({receipt.cost_bps} bps below the reference rate)")
    for step, t in receipt.timeline:
        out(f"   {t:>6.1f}s  {step}")
    for sl in receipt.conversion.slices:
        out(f"   slice via {sl['route']:<9} {sl['usd_in']:>10,.2f} USD -> {sl['krw_out']:>14,.0f} KRW")

    line()
    out("2. A buyer-side agent receives forged terms (payment address swapped)")
    from dataclasses import replace

    terms, invoice_id = rt.seller.issue_terms("INV-FORGED", 5_000 * 10**6, rt.clock())
    forged = rt.orchestrator.settle(replace(terms, pay_to="0xAttacker"), invoice_id, rt.buyer)
    out(f"   status            {forged.status}: {forged.problems[0]}")

    line()
    out("3. The won strengthens to 1,385: the pool is now mispriced and the agent trades the gap")
    rt.set_rate(1385)
    for _ in range(6):
        entry = rt.tick()
        if entry["kind"] == "trade":
            out(f"   trade   {entry['side']:<8} {entry['trade_usd']:>10,.2f} USD   profit {entry['profit_usd']:>7,.2f} USD   {entry['reason']}")
        else:
            out(f"   {entry['kind']:<7} {entry.get('reason', '')}")
            break

    line()
    out("4. The operator talks to the agent")
    for message in ("거래 크기 3000달러", "보수적으로 운영해", "why", "status"):
        out(f"   > {message}")
        out(f"     {rt.chat.handle(message).reply}")

    line()
    s = snap()
    out(f"Result: NAV {s['nav_usd']:,.2f} USD | spread capture {s['realized_profit_usd']:,.2f} | "
        f"desk spread {s['spread_income_usd']:,.2f} | trades {s['trades']} | refusals {s['refusals']} | paused {s['paused']}")
    return 0 if receipt.status == "settled" and forged.status == "rejected" else 1


def run_serve(mode: str, host: str, port: int) -> int:
    import uvicorn

    from .runtime import build_chain, build_sim
    from .server import create_app

    runtime = build_sim() if mode == "sim" else build_chain()
    uvicorn.run(create_app(runtime), host=host, port=port, log_level="info")
    return 0


def run_hsp_probe(url: str, output: Path) -> int:
    from .hsp_mcp import list_tools
    from .settlement import HSP_TOOLS

    tools = list_tools(url)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(tools, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    names = [tool["name"] for tool in tools]
    missing = [name for name in HSP_TOOLS if name not in names]
    print(f"{len(tools)} tools: {', '.join(names)}")
    print(f"schemas written to {output}")
    if missing:
        print(f"missing required tools: {', '.join(missing)}")
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="wonway", description="WonWay agent")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="run the in-memory end-to-end demo")
    serve = sub.add_parser("serve", help="start the dashboard and API")
    serve.add_argument("--mode", choices=("sim", "chain"), default="sim")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    probe = sub.add_parser("hsp-probe", help="save the live HSP tool schemas (needs the IP allowlist)")
    probe.add_argument("--url", default="https://mcp-qa.hashkeymerchant.com/")
    probe.add_argument("--output", type=Path, default=Path("docs/hsp-tools.json"))
    args = parser.parse_args(argv)

    if args.command == "demo":
        return run_demo()
    if args.command == "serve":
        return run_serve(args.mode, args.host, args.port)
    return run_hsp_probe(args.url, args.output)


if __name__ == "__main__":
    sys.exit(main())
