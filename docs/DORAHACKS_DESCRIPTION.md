**Demo video (82 s: dashboard on HSK Chain testnet, the live HSP payment, HSKSwap trades):** https://youtu.be/FoRTAWa1UYE

**Website:** https://team-pj-lab.github.io/hsk-horizon-hackathon-2026-wonway/

**Demo Day:** both team members will pitch in person in Seoul on December 5.

WonWay is also entered in Agent Payments & A2A Settlement as [WonWay A2A Settlement](https://dorahacks.io/build/52848). Same codebase; that page covers the agent-to-agent settlement side.

## The problem
Korean exporters are paid in US dollars but need won. A bank wire collects fees at several banks, the FX margin is not quoted up front, and crediting the exporter can take more than a day. Korea is preparing won stablecoins and companies are starting to run AI agents. WonWay is the settlement rail for that moment.

## What WonWay does
- **Seller agent** registers the invoice terms (hash, amount, expiry) in a SettlementRegistry on HSK Chain.
- **Buyer agent** checks the terms it received against the on-chain record, so a swapped payment address or amount is rejected before any money moves. It then builds an HSP Payment Mandate and pays in a USD stablecoin.
- **FX desk agent** delivers KRW to the seller from desk inventory at the market rate minus a quoted spread (20 bps). If inventory runs short, it converts on the DEX in slices sized to stay inside an on-chain deviation guard.
- The same agent **trades the KRW/USD pool**: it captures the spread when the pool drifts from the market rate and rebalances its inventory at a bounded cost.
- Operators **steer it in Korean or English**: trade size, check frequency, risk profile, target KRW share, and "why did you do that?"

## Risk limits live in the contract
FxDesk enforces rate freshness, a per-update rate-jump limit, per-trade and daily caps, a deviation guard and a drawdown breaker that pauses the desk. The agent can trade but cannot withdraw. Chat can tighten the agent's own settings but never loosen what the contract enforces.

## Live on HSK Chain testnet (chain 133)
- **Trades on HSKSwap.** The desk swaps through HSKSwap's SwapRouter02 in a tKRW/tUSD V3 pool (0.05% fee). The pool opened 547 bps above the reference rate; in three trades over 52 seconds the agent brought it to 5 bps and captured 673.50 USD ([trade 1](https://testnet-explorer.hskchain.net/tx/0xd2d42b96493474fea4c0abeb71e091a7a417d17d96e76a4c6e2116f2a35b992b), [trade 2](https://testnet-explorer.hskchain.net/tx/0xa06764578b5d275094fc8f9095bf3e52093ccc6316690c4caa77d6a54b66f0f5), [trade 3](https://testnet-explorer.hskchain.net/tx/0x38633174cfc030efb1a0d4bf1adf609b8da3580f8eacca06125a47e1485e875d), [pool](https://testnet-explorer.hskchain.net/address/0x7E09e365591191CdBF99C87FF8e0c945D09364Bd)).
- 7 contracts deployed and source-verified on Blockscout: [FxDesk](https://testnet-explorer.hskchain.net/address/0x547457E7EFB89e0cD29A52a69e26526bC55EAC15#code), [SettlementRegistry](https://testnet-explorer.hskchain.net/address/0x66b36850daB1149bEFE40216c025826037706379#code), [UniV3Adapter for HSKSwap](https://testnet-explorer.hskchain.net/address/0x021fC5Fe3228c111B8215E0335d5ADEd040f631b#code), [all addresses](https://github.com/TEAM-PJ-LAB/hsk-horizon-hackathon-2026-wonway/blob/main/deployments/133.json)
- Recorded run: a 20,000 USD invoice settled to 26,564,564 KRW at 1,328.23 (20 bps from the market rate) in 23.7 s, with 4 on-chain transactions.
- 200 automated tests: 59 Hardhat, 130 Python, and 11 end-to-end tests against a local chain. The HSKSwap setup script is tested against the official Uniswap V3 contracts.

## Tracks
- **AI Agent Trading**: on-chain spread capture and inventory rebalancing under contract-enforced limits, with a conversational control panel.
- **Agent Payments & A2A Settlement**: seller and buyer agents, terms verification against the chain, HSP Payment Mandate, on-chain settlement record.

## Status, stated plainly
- HSP is live on the QA gateway: on 2 Dec 2026 an invoice was paid in Sepolia USDC through HSP and settled in KRW by the FX desk ([record](https://github.com/TEAM-PJ-LAB/hsk-horizon-hackathon-2026-wonway/blob/main/docs/HSP_LIVE_RUN.md)). The dashboard's demo invoices use a local stand-in. Every KRW leg and every record is on HSK Chain.
- tKRW is a valueless test token because no regulated KRW stablecoin is live yet. The KRW leg is one address in the configuration.
- The HSKSwap pool is our own tKRW/tUSD pool with one team position, because no KRW stablecoin pool exists yet.

## Roadmap
1. HSK Chain mainnet deployment, then HSP production payments.
2. A regulated KRW stablecoin in place of tKRW once one is issued, in HSKSwap pools with outside liquidity.
3. On-chain verification of HSP payment receipts in place of the trusted attester.
4. Multi-corridor support (KRW/HKD, KRW/USD) and exporter-side accounting exports.

## Tech stack
Solidity 0.8.24, OpenZeppelin 5, Hardhat; Python agent (web3.py, FastAPI dashboard); HSP Agentic Payment client over MCP (live on the QA gateway); HSK Chain testnet.

## Team
Team PJ (Korea): Bugeon Park (engineering), Woojin Jeong (product and pitch).
