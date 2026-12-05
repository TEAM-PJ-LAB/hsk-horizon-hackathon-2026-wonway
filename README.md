# WonWay

**Agent-to-agent KRW trade settlement with an AI FX desk, built on HSK Chain.**

A Korean exporter's agent invoices an overseas buyer's agent. The buyer's agent pays in a USD
stablecoin through HSP (HashKey Settlement Platform). WonWay's FX agent delivers KRW to the
seller within seconds, at the real exchange rate minus a small quoted spread, inside risk
limits that are enforced on-chain.

**Demo video (82 s: dashboard on HSK Chain testnet, the live HSP payment, HSKSwap trades):** https://youtu.be/FoRTAWa1UYE

**Website:** https://team-pj-lab.github.io/hsk-horizon-hackathon-2026-wonway/

Built for the **HSK Chain Horizon Hackathon · Seoul**, entering both tracks ([WonWay](https://dorahacks.io/build/52837) in AI Agent Trading, [WonWay A2A Settlement](https://dorahacks.io/build/52848) in Agent Payments & A2A Settlement):

| Track | What WonWay does |
| --- | --- |
| AI Agent Trading | An FX desk agent watches a KRW/USD pool against the real exchange rate, captures the spread when the pool drifts, rebalances its inventory at a bounded cost, and can be steered in plain Korean or English. |
| Agent Payments & A2A Settlement | A seller agent publishes payment terms, a buyer agent verifies them against the chain and turns them into an HSP Payment Mandate, and every step of the settlement is recorded on-chain. |

> **About tKRW.** No regulated KRW stablecoin is live yet, so the demo uses `tKRW`, a
> valueless test token. WonWay is token-agnostic: the KRW leg is one address in the
> configuration and can point at a bank-issued KRW stablecoin once one exists.

## Live on HSK Chain mainnet

Deployed on 2026-12-05 to HSK Chain mainnet (chain 177). All seven contracts are source-verified on
[Blockscout](https://hsk.blockscout.com). The owner key and the agent key are separate: only the owner
can change limits or withdraw; the agent key (operator, rate updater and payment attester) can only
trade and settle within the contract limits. Full record: `deployments/177.json`.

| Contract | Address |
| --- | --- |
| FxDesk | [0x547457E7EFB89e0cD29A52a69e26526bC55EAC15](https://hsk.blockscout.com/address/0x547457E7EFB89e0cD29A52a69e26526bC55EAC15) |
| SettlementRegistry | [0x66b36850daB1149bEFE40216c025826037706379](https://hsk.blockscout.com/address/0x66b36850daB1149bEFE40216c025826037706379) |
| UniV3Adapter (HSKSwap) | [0x129768C5cbFE579006C37c32130CEBAdB3ad6221](https://hsk.blockscout.com/address/0x129768C5cbFE579006C37c32130CEBAdB3ad6221) |
| DemoPool | [0xFF2d5A8D0dc0b35a749D19bB73436104B5010e5C](https://hsk.blockscout.com/address/0xFF2d5A8D0dc0b35a749D19bB73436104B5010e5C) |
| DemoPoolAdapter | [0xB2C89a3D7C7ac85c14C919c943ddB8068cFadab7](https://hsk.blockscout.com/address/0xB2C89a3D7C7ac85c14C919c943ddB8068cFadab7) |
| tUSD (test token) | [0xf475bA94aEfA5d56aF0cdFB5217305A12848C56F](https://hsk.blockscout.com/address/0xf475bA94aEfA5d56aF0cdFB5217305A12848C56F) |
| tKRW (test token, no value) | [0x7796c96A0f15e0B98846ae43aB56f1Fd6376cce0](https://hsk.blockscout.com/address/0x7796c96A0f15e0B98846ae43aB56f1Fd6376cce0) |

| Role | Address |
| --- | --- |
| Owner (limits, withdrawals) | `0xB95eeA721204118b34266B8822bB4cFa3f2eF76D` |
| Agent (operator, rate updater, attester) | `0x0B0AC89EAD330b0e382888A6457425C6aE067404` |

The settlement and trading records shown in the demo were produced on testnet (next section).

## Live on HSK Chain testnet

Deployed on 2026-12-01 to HSK Chain testnet (chain id 133). Deploying and seeding the stack cost
0.0065 test HSK. Addresses are in [`deployments/133.json`](deployments/133.json).
All seven contracts the team deployed, including the HSKSwap `UniV3Adapter`, are source-verified on the explorer (FxDesk as a partial match, see
[Run on a chain](#run-on-a-chain)).

| Contract | Address (Blockscout) |
| --- | --- |
| tUSD | [`0xf475bA94aEfA5d56aF0cdFB5217305A12848C56F`](https://testnet-explorer.hskchain.net/address/0xf475bA94aEfA5d56aF0cdFB5217305A12848C56F) |
| tKRW | [`0x7796c96A0f15e0B98846ae43aB56f1Fd6376cce0`](https://testnet-explorer.hskchain.net/address/0x7796c96A0f15e0B98846ae43aB56f1Fd6376cce0) |
| DemoPool | [`0xFF2d5A8D0dc0b35a749D19bB73436104B5010e5C`](https://testnet-explorer.hskchain.net/address/0xFF2d5A8D0dc0b35a749D19bB73436104B5010e5C) |
| DemoPoolAdapter | [`0xB2C89a3D7C7ac85c14C919c943ddB8068cFadab7`](https://testnet-explorer.hskchain.net/address/0xB2C89a3D7C7ac85c14C919c943ddB8068cFadab7) |
| SettlementRegistry | [`0x66b36850daB1149bEFE40216c025826037706379`](https://testnet-explorer.hskchain.net/address/0x66b36850daB1149bEFE40216c025826037706379) |
| FxDesk | [`0x547457E7EFB89e0cD29A52a69e26526bC55EAC15`](https://testnet-explorer.hskchain.net/address/0x547457E7EFB89e0cD29A52a69e26526bC55EAC15) |
| HSKSwapPool (tKRW/tUSD, 0.05%) | [`0x7E09e365591191CdBF99C87FF8e0c945D09364Bd`](https://testnet-explorer.hskchain.net/address/0x7E09e365591191CdBF99C87FF8e0c945D09364Bd) |
| UniV3Adapter | [`0x021fC5Fe3228c111B8215E0335d5ADEd040f631b`](https://testnet-explorer.hskchain.net/address/0x021fC5Fe3228c111B8215E0335d5ADEd040f631b) |

Since 2026-12-02 the desk trades on **HSKSwap**: `npm run hskswap:testnet` opened a tKRW/tUSD
pool on HSKSwap's V3 factory (`0x2dC2…f3A0`), seeded one liquidity position and pointed FxDesk at
a `UniV3Adapter` for HSKSwap's `SwapRouter02` (`0xa691…4237`). The DemoPool of the first
deployment is no longer used.

**First HSKSwap trades.** The pool opened at 1,400 KRW per USD while the reference rate was
1,327.45, a 547 bps gap. In its first three ticks (52 seconds) the agent sold USD into the pool,
each trade inside the desk's per-trade cap and deviation guard:

| Trade | USD in | KRW out | Rate | Edge over the reference | Transaction |
| --- | --- | --- | --- | --- | --- |
| 1 | 10,000.00 | 13,846,365 | 1,384.64 | +430.80 USD | [`0xd2d4…992b`](https://testnet-explorer.hskchain.net/tx/0xd2d42b96493474fea4c0abeb71e091a7a417d17d96e76a4c6e2116f2a35b992b) |
| 2 | 10,000.00 | 13,559,179 | 1,355.92 | +214.46 USD | [`0xa067…f0f5`](https://testnet-explorer.hskchain.net/tx/0xa06764578b5d275094fc8f9095bf3e52093ccc6316690c4caa77d6a54b66f0f5) |
| 3 | 5,218.37 | 6,964,609 | 1,334.63 | +28.24 USD | [`0x3863…875d`](https://testnet-explorer.hskchain.net/tx/0x38633174cfc030efb1a0d4bf1adf609b8da3580f8eacca06125a47e1485e875d) |

The pool ended 5 bps from the reference rate, with 673.50 USD captured. Every transaction the
agent sends is listed in the dashboard with an explorer link.

**First live HSP payment.** On 2026-12-02 an invoice was paid through HSP's QA gateway and settled
in KRW on HSK Chain, end to end, with `python -m wonway hsp-pay --usd 5`
([full record](docs/HSP_LIVE_RUN.md)):

| Step | Where | Transaction |
| --- | --- | --- |
| Buyer agent pays 5.00 USD (5.001501 USDC, EIP-3009 via the HSP Gateway); HSP attributes it to Team PJ | Ethereum Sepolia | [`0x719c…28b9`](https://sepolia.etherscan.io/tx/0x719cc004a1e8db2f6ba607863f192de96bdf9a21f738801427e89f85f8d028b9) |
| Payment attested in SettlementRegistry | HSK Chain testnet | [`0x1bec…55ad`](https://testnet-explorer.hskchain.net/tx/0x1bec916429484bd9dedcd84371aab1388f700d99a6306f795d65b0d6eb2a55ad) |
| FX desk pays the seller 6,624 tKRW at 1,324.80 | HSK Chain testnet | [`0x2593…871a`](https://testnet-explorer.hskchain.net/tx/0x2593ee56dd1e8dcd600b97fd235f76c960e5d24bb11936b5b191686889b5871a) |

The whole invoice took 79.5 s, including the operator reading and confirming the HSP payment;
HSP broadcast the transfer at 23:14:50 KST and it was in a block 11 s later.

## Try it in one minute

No chain, no keys, no network needed. The simulator follows the contracts rule for rule.

```bash
cd agent
python -m wonway demo                      # prints a full settlement, a forged-terms rejection, spread capture and chat
pip install fastapi uvicorn
python -m wonway serve                     # dashboard at http://127.0.0.1:8000
```

## How it works

```
 Seller agent                Buyer agent                 WonWay FX agent
     │  payment terms             │                            │
     ├───────────────────────────►│  verify terms against      │
     │  registerInvoice           │  the on-chain record       │
     ├──────────► SettlementRegistry ◄── attestPayment ────────┤  (payment verified
     │                            │  HSP Payment Mandate       │   through the HSP gateway)
     │                            ├──────────► HSP             │
     │                                                         │  fillInvoiceInternal / fillInvoice
     │◄──────────────── tKRW ────────────── FxDesk ◄───────────┤
     │                                         │  swap         │  swap (spread capture, rebalancing)
     │                                         └──► DEX pool ◄─┘
```

**Contracts** (`contracts/`, Solidity 0.8.24)

- `FxDesk` holds the desk inventory. The agent is its operator and can trade only through it.
  The contract enforces a fresh reference rate, a jump guard on rate updates, per-trade and
  daily caps, a deviation guard (execution may not be worse than the reference rate by more
  than a set number of basis points) and a drawdown breaker that pauses the desk.
  Inventory fills are bounded on both sides, so a compromised operator can neither short-change
  a seller nor overpay one. The operator can never withdraw.
- `SettlementRegistry` records each invoice from registration to payment to delivery, with an
  optional gate on the official HSK Chain KYC SBT. One HSP payment can settle one invoice.
- `ISwapAdapter` keeps the desk independent of any one DEX ABI. Adapters for a
  constant-product pool and for a Uniswap-V3-style `SwapRouter02` are included; on testnet the
  desk trades through HSKSwap's `SwapRouter02`.

**Agent** (`agent/`, Python 3.11+, standard library only for the core)

- **Spread capture.** Computes the profit-maximising trade size in closed form, clamps it to
  the limits, and refuses trades without enough edge.
- **Invoice conversion.** Pays the seller from desk inventory at the reference rate minus a
  quoted spread (20 bps by default). When inventory runs short it falls back to the pool in
  slices sized by bisection to stay inside the on-chain guard.
- **Inventory rebalancing.** Restores the KRW/USD mix on the pool only when the cost is
  acceptable, and never fights its own spread trades.
- **Buyer-side verification.** The buyer agent recomputes the terms hash and compares payee,
  amount and expiry with the on-chain record, so terms altered between quote and payment are
  rejected before any money moves.
- **Conversation.** Status, reasons, pause/resume, risk profile, trade size, check frequency,
  minimum edge, desk spread and target inventory mix, in Korean or English. Chat can tighten the
  agent but can never loosen a limit the contract enforces.
- **Journal.** Every trade, fill, refusal and halt is recorded with its reason.

## Numbers from the simulator

A 20,000 USD invoice against a pool of 1,000,000 USD / 1,400,000,000 KRW at 1,400 KRW per USD:

| Route | KRW delivered | Effective rate | Cost to the seller |
| --- | --- | --- | --- |
| Desk inventory (default) | 27,944,000 | 1,397.20 | 20 bps |
| Pool only, 6 guarded slices | 27,751,236 | 1,387.56 | 89 bps |

## Run on a chain

```bash
cp .env.example .env                 # or: cd contracts && npm run wallet:new (fresh project-only key)
cd contracts && npm install
npm run deploy:testnet               # HSK Chain testnet (133); writes deployments/133.json
npm run rate:testnet                 # owner sets the desk to today's USD/KRW (or RATE=1330.89 npm run rate:testnet)
npm run verify:testnet               # publish the Solidity sources on the explorer (see note below)
npm run hskswap:testnet              # move the desk's venue to an HSKSwap pool (see below)
cd ../agent && pip install -e ".[chain,server,hsp]"
python -m wonway serve --mode chain  # dashboard at http://127.0.0.1:8000
python -m wonway hsp-pay --usd 5     # one invoice with a live HSP QA payment (needs the IP allowlist)
```

The agent reads keys from the repository's `.env` (the environment wins) and finds
`deployments/133.json` from the repository root, so it can be started from `agent/` or the root.
In chain mode the dashboard lists every transaction the agent sends, with a link to the
explorer, and each invoice row links to its register, attest and fill transactions.

The testnet explorer rejects requests over about 100 KB. FxDesk's sources with their OpenZeppelin
imports are 161 KB, so `verify` retries FxDesk with the comments stripped from the library files
only; the explorer then shows it as a partial match (same code, different metadata hash). The
project's own Solidity files are published verbatim.

**HSKSwap venue.** `npm run hskswap:testnet` creates a tKRW/tUSD pool on HSKSwap (a Uniswap V3
fork, fee tier 0.05%), seeds one liquidity position (100,000 tUSD and the matching tKRW, ±20%
around the start price), deploys a `UniV3Adapter` for HSKSwap's `SwapRouter02` and points FxDesk
at it with `setAdapter`. The agent then reads the pool price from `slot0` and `liquidity` (inside
the active range a V3 pool trades like a constant-product pool with virtual reserves, so the
same sizing logic applies) and takes exact quotes from HSKSwap's `QuoterV2`. FxDesk's limits are
unchanged: every router call carries a minimum output at or above the desk's guard. Before using
them, the script checks that the router and the quoter report the same factory and that the fee
tier exists; it is safe to run again. `npm run hskswap:local` does the same on a local node
against the official Uniswap V3 contracts.

The agent may move the on-chain reference rate by at most 5% per update. `npm run rate:testnet`
is the owner's override for a larger move (it calls `FxDesk.forceSetRate`).

Gas: deploying and seeding the full stack uses about 6.7 million gas (0.0065 HSK on testnet at
1 gwei). Get test HSK from the [faucet](https://faucet.hsk.xyz/faucet).
`npm run deploy:mainnet` deploys the same stack to HSK Chain mainnet (177); set `OPERATOR_ADDRESS` to keep the agent key separate from the owner.

## Tests

```bash
cd contracts && npm test             # 59 Hardhat tests (9 run scripts/hskswap.js against Uniswap V3)
cd agent && python -m pytest         # 130 tests; 11 more run against a local node:
#   (cd contracts && npm run node) & (cd contracts && npm run deploy:local)
#   WONWAY_LOCAL_RPC=http://127.0.0.1:8545 python -m pytest tests/test_onchain_local.py          # 6, demo pool
#   (cd contracts && npm run hskswap:local)
#   WONWAY_LOCAL_RPC=http://127.0.0.1:8545 python -m pytest tests/test_onchain_local_hskswap.py  # 5, HSKSwap V3
```

## Status and known limits

| Area | State |
| --- | --- |
| Contracts, agent, settlement flow, chat, dashboard, CLI | Done and tested |
| On-chain execution (web3) | Verified end to end on a local node (11 tests: 6 on the demo pool, 5 on Uniswap V3) |
| HSK Chain mainnet deployment | Live since 2026-12-05; all contracts source-verified, owner and agent keys separated; `deployments/177.json` |
| HSK Chain testnet deployment | Live since 2026-12-01; addresses above and in `deployments/133.json` |
| Live HSP payment | Live on HSP's QA gateway since 2026-12-02: `wonway hsp-pay` runs create_order, prepare_payment, local EIP-712 signing, finalize, submit and query_payment ([first payment](docs/HSP_LIVE_RUN.md)). The dashboard's demo invoices still use the local stand-in, so they need no wallet confirmation |
| HSKSwap venue | Live on testnet since 2026-12-02 (trades above). The tKRW/tUSD pool is the team's own, with one position, because no KRW stablecoin pool exists yet |

Other limits worth knowing: the free reference-rate sources publish daily rates, not ticks; the
settlement agent that attests HSP payments is a trusted role; and tKRW has no value.

## Roadmap

1. HSP production payments (HSK Chain mainnet deployment done on 2026-12-05).
2. A regulated KRW stablecoin in place of tKRW once one is issued, in HSKSwap pools with outside liquidity.
3. On-chain verification of HSP payment receipts in place of the trusted attester.
4. Multi-corridor support (KRW/HKD, KRW/USD) and exporter-side accounting exports.

## Team

Team PJ: Bugeon Park (engineering), Woojin Jeong (product and pitch).

## License

MIT
