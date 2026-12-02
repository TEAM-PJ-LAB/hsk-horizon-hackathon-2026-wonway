**Demo video (82 s: dashboard on HSK Chain testnet, the live HSP payment, HSKSwap trades):** https://youtu.be/FoRTAWa1UYE

**Website:** https://team-pj-lab.github.io/hsk-horizon-hackathon-2026-wonway/

**Demo Day:** both team members will pitch in person in Seoul on December 5.

WonWay is also entered in AI Agent Trading as [WonWay](https://dorahacks.io/build/52837). Same codebase; this page covers the agent-to-agent settlement side.

## The problem
A Korean exporter invoices an overseas buyer in US dollars and needs won. A bank wire collects fees at several banks, the FX margin is not quoted up front, and crediting the exporter can take more than a day. An invoice forwarded from inbox to inbox can also be altered on the way, for example with a different payee address. Once companies run AI agents, those agents need a way to agree terms and pay without trusting a forwarded document.

## How a settlement runs
1. **Seller agent** publishes payment terms (invoice number, payee address, USD amount, expiry) and registers their hash in a SettlementRegistry contract on HSK Chain.
2. **Buyer agent** recomputes the hash and compares payee, amount and expiry with the on-chain record and its own spending policy. A swapped address or amount is rejected before any money moves.
3. The buyer agent turns accepted terms into an **HSP Cart Mandate**: amount in USD, network and token copied from HSP's `get_chain_config`, no `merchant_authorization` (HSP adds it), merchant name "Team PJ".
4. **HSP order, wallet signature, HSP Gateway**: `prepare_payment` locks the quote and returns EIP-712 data, the operator confirms recipient, payer and amount, the wallet signs locally, and `finalize_payment` / `submit_payment` hand it to the HSP Gateway. `query_payment` confirms the payment is in a block and attributed to Team PJ.
5. The orchestrator **attests** the payment in SettlementRegistry and the **FX agent** pays the seller in KRW at the market rate minus a quoted 20 bps spread, from desk inventory or through HSKSwap when inventory runs short. Every step shows up in the dashboard with an explorer link.

## First live HSP payment (2 Dec 2026)
- An invoice of 5.00 USD paid through **HSP's QA gateway**: 5.001501 USDC on Ethereum Sepolia, EIP-3009 via the HSP Gateway, attributed to Team PJ ([Sepolia tx](https://sepolia.etherscan.io/tx/0x719cc004a1e8db2f6ba607863f192de96bdf9a21f738801427e89f85f8d028b9)).
- Attested in SettlementRegistry ([tx](https://testnet-explorer.hskchain.net/tx/0x1bec916429484bd9dedcd84371aab1388f700d99a6306f795d65b0d6eb2a55ad)); the FX desk then paid the seller 6,624 tKRW at 1,324.80 ([tx](https://testnet-explorer.hskchain.net/tx/0x2593ee56dd1e8dcd600b97fd235f76c960e5d24bb11936b5b191686889b5871a)).
- 79.5 s end to end, including the operator confirming the payment; HSP broadcast to block inclusion took 11 s. [Full record](https://github.com/TEAM-PJ-LAB/hsk-horizon-hackathon-2026-wonway/blob/main/docs/HSP_LIVE_RUN.md).

## Live on HSK Chain testnet (chain 133)
- [SettlementRegistry](https://testnet-explorer.hskchain.net/address/0x66b36850daB1149bEFE40216c025826037706379#code) and [FxDesk](https://testnet-explorer.hskchain.net/address/0x547457E7EFB89e0cD29A52a69e26526bC55EAC15#code) are deployed and source-verified, with [all addresses](https://github.com/TEAM-PJ-LAB/hsk-horizon-hackathon-2026-wonway/blob/main/deployments/133.json) in the repo.
- Recorded run: a 20,000 USD invoice settled to 26,564,564 KRW at 1,328.23 (20 bps from the market rate) in 23.7 s, with 4 on-chain transactions.
- A forged invoice (changed payee address) is rejected by the buyer agent before payment; this is covered by the test suite.
- 200 automated tests: 59 Hardhat, 130 Python (including the HSP flow against a gateway that follows the live tool schemas), and 11 end-to-end tests against a local chain.

## Status, stated plainly
- **HSP:** live on the QA gateway (Sepolia test USDC), run from the CLI (`python -m wonway hsp-pay`). The dashboard's demo invoices use a local stand-in that enforces the same order rules, so they run without a wallet confirmation. The agent counts a payment as settled at `payment-included`; it can wait for `payment-safe` or `payment-finalized` instead.
- **tKRW** is a valueless test token because no regulated KRW stablecoin is live yet. The KRW leg is one address in the configuration.
- The settlement attester is a trusted role for now. Verifying HSP receipts on-chain is on the roadmap.

## Roadmap
1. HSK Chain mainnet deployment, then HSP production payments.
2. A regulated KRW stablecoin in place of tKRW once one is issued, in HSKSwap pools with outside liquidity.
3. On-chain verification of HSP payment receipts in place of the trusted attester.
4. Multi-corridor support (KRW/HKD, KRW/USD) and exporter-side accounting exports.

## Tech stack
Solidity 0.8.24, OpenZeppelin 5, Hardhat; Python agent (web3.py, FastAPI dashboard); HSP Agentic Payment client over MCP; HSK Chain testnet.

## Team
Team PJ (Korea): Bugeon Park (engineering), Woojin Jeong (product and pitch).
