**Demo video (46 s, live on HSK Chain testnet):** https://youtu.be/DcpSUCbOWSQ

**Website:** https://team-pj-lab.github.io/hsk-horizon-hackathon-2026-wonway/

WonWay is also entered in AI Agent Trading as [WonWay](https://dorahacks.io/build/52837). Same codebase; this page covers the agent-to-agent settlement side.

## The problem
A Korean exporter invoices an overseas buyer in US dollars and needs won. The money takes days and several banks, and an invoice forwarded from inbox to inbox can be altered on the way, for example with a different payee address. Once companies run AI agents, those agents need a way to agree terms and pay without trusting a forwarded document.

## How a settlement runs
1. **Seller agent** publishes payment terms (invoice number, payee address, USD amount, expiry) and registers their hash in a SettlementRegistry contract on HSK Chain.
2. **Buyer agent** recomputes the hash and compares payee, amount and expiry with the on-chain record and its own spending policy. A swapped address or amount is rejected before any money moves.
3. The buyer agent turns accepted terms into an **HSP Cart Mandate**: amount in USD, network and token copied from HSP's `get_chain_config`, no `merchant_authorization` (HSP adds it), merchant name "Team PJ".
4. **HSP order, wallet signature, HSP Gateway**: the USD stablecoin payment executes on-chain and `query_payment` confirms it is attributed to the team. This step goes live once our HSP access is confirmed (see Status).
5. The orchestrator **attests** the payment in SettlementRegistry and the **FX agent** pays the seller in KRW at the market rate minus a quoted 20 bps spread, from desk inventory or through HSKSwap when inventory runs short. Every step shows up in the dashboard with an explorer link.

## Live on HSK Chain testnet (chain 133)
- [SettlementRegistry](https://testnet-explorer.hskchain.net/address/0x66b36850daB1149bEFE40216c025826037706379#code) and [FxDesk](https://testnet-explorer.hskchain.net/address/0x547457E7EFB89e0cD29A52a69e26526bC55EAC15#code) are deployed and source-verified, with [all addresses](https://github.com/TEAM-PJ-LAB/hsk-horizon-hackathon-2026-wonway/blob/main/deployments/133.json) in the repo.
- Recorded run: a 20,000 USD invoice settled to 26,564,564 KRW at 1,328.23 (20 bps from the market rate) in 23.7 s, with 4 on-chain transactions.
- A forged invoice (changed payee address) is rejected by the buyer agent before payment; this is covered by the test suite.
- 188 automated tests: 59 Hardhat, 118 Python, and 11 end-to-end tests against a local chain.

## Status, stated plainly
- **HSP:** our QA access request is in (row 54 of the HSP QA access sheet, 2 Dec 2026). Until access is confirmed, the USD leg runs on a local stand-in that enforces the same order rules: USD-only mandate, no `merchant_authorization`, one payment per order. The MCP client for the HSP QA server is in the repo (`agent/wonway/settlement.py`, `agent/wonway/hsp_mcp.py`); the signing leg will be wired against the live tool schemas once we can read them.
- **tKRW** is a valueless test token because no regulated KRW stablecoin is live yet. The KRW leg is one address in the configuration.
- The settlement attester is a trusted role for now. Verifying HSP receipts on-chain is on the roadmap.

## Roadmap
1. Live HSP QA payments, then HSK Chain mainnet deployment.
2. A regulated KRW stablecoin in place of tKRW once one is issued, in HSKSwap pools with outside liquidity.
3. On-chain verification of HSP payment receipts in place of the trusted attester.
4. Multi-corridor support (KRW/HKD, KRW/USD) and exporter-side accounting exports.

## Tech stack
Solidity 0.8.24, OpenZeppelin 5, Hardhat; Python agent (web3.py, FastAPI dashboard); HSP Agentic Payment client over MCP; HSK Chain testnet.

## Team
Team PJ (Korea): Bugeon Park (engineering), Woojin Jeong (product and pitch).
