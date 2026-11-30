# WonWay

**Agent-to-agent KRW trade settlement with an AI FX desk, built on HSK Chain.**

A Korean exporter's agent invoices an overseas buyer's agent. The buyer's agent pays in a USD
stablecoin through HSP (HashKey Settlement Platform), and WonWay's FX agent converts the
proceeds into KRW for the seller on HSKSwap, inside risk limits that are enforced on-chain.

Built for the **HSK Chain Horizon Hackathon · Seoul**, entering both tracks:

| Track | What WonWay does |
| --- | --- |
| AI Agent Trading | An FX desk agent that watches a KRW/USD pool against the real exchange rate, captures the spread when the pool drifts, and converts invoice proceeds in guarded slices. |
| Agent Payments & A2A Settlement | A seller agent publishes payment terms, a buyer agent turns them into an HSP Payment Mandate, and every step of the settlement is recorded on-chain. |

> **About tKRW.** No regulated KRW stablecoin is live yet, so the demo uses `tKRW`, a
> valueless test token. WonWay is token-agnostic: the KRW leg is one address in the
> configuration and can point at a bank-issued KRW stablecoin once one exists.

## How it works

```
 Seller agent                Buyer agent                 WonWay FX agent
     │  payment terms             │                            │
     ├───────────────────────────►│                            │
     │  registerInvoice           │  HSP Payment Mandate       │
     ├──────────► SettlementRegistry ◄── attestPayment ────────┤  (payment verified
     │                            │  sign + gateway settle     │   through the HSP gateway)
     │                            ├──────────► HSP             │
     │                                                         │  fillInvoice (sliced)
     │◄──────────────── tKRW ────────────── FxDesk ◄───────────┤
     │                                         │  swap         │  swap (spread capture)
     │                                         └──► HSKSwap ◄──┘
```

- **`FxDesk`** holds the desk inventory. The agent is its operator and can trade only through
  it. The contract enforces a fresh reference rate, a jump guard on rate updates, per-trade and
  daily caps, a deviation guard (execution may not be worse than the reference rate by more
  than a set number of basis points) and a drawdown breaker that pauses the desk. The operator
  can never withdraw.
- **`SettlementRegistry`** records each invoice from registration to payment to delivery, with
  an optional gate on the official HSK Chain KYC SBT. One HSP payment can settle one invoice.
- **The agent** computes the profit-maximising trade size in closed form, clamps it to the
  limits, refuses trades without enough edge, and writes every decision and refusal to a journal.

## Repository layout

```
contracts/   Solidity 0.8.24 + Hardhat: FxDesk, SettlementRegistry, test tokens, venue adapters
agent/       Python agent: pricing math, risk engine, rate feed, simulator, agent loop
```

## Status

| Component | State |
| --- | --- |
| Contracts (`FxDesk`, `SettlementRegistry`, adapters, test tokens) | Done, 45 tests passing |
| FX agent core (math, risk, rate feed, simulator, agent loop) | Done, 54 tests passing |
| HSP payment flow (seller/buyer agents, mandate, gateway) | In progress |
| Chat dashboard and API server | In progress |
| HSK Chain testnet deployment | In progress |

## Quick start

```bash
# contracts
cd contracts
npm install
npm test

# agent (standard library only for the core)
cd ../agent
python -m pytest
```

Requires Node.js 18+ and Python 3.11+.

## Team

Team PJ: Bugeon Park (engineering), Woojin Jeong (product and pitch).

## License

MIT
