# DoraHacks submission text

**Project name:** WonWay

**One-liner:**
Two companies' AI agents settle a cross-border invoice in seconds: paid in USD through HSP, delivered in KRW by an AI FX desk whose limits live on HSK Chain.

**Tracks:** AI Agent Trading; Agent Payments & A2A Settlement

**Tags:** AI Agent, DeFi, PayFi, Stablecoin, FX, HSP, HSK Chain

**Description:** the text submitted on DoraHacks is [DORAHACKS_DESCRIPTION.md](DORAHACKS_DESCRIPTION.md). Earlier draft:

Korean exporters are paid in dollars and need won. Today that takes days and several banks.
WonWay is the rail for the moment both sides run AI agents.

- The seller's agent registers its payment terms on HSK Chain. The buyer's agent checks the
  terms it received against that record, so a swapped payment address or amount is rejected
  before any money moves, then builds an HSP Payment Mandate and pays in a USD stablecoin.
- WonWay's FX agent delivers KRW to the seller from desk inventory at the real exchange rate
  minus a quoted spread (20 bps in the demo). If inventory runs short it converts on the DEX in
  slices sized to stay inside an on-chain deviation guard.
- The same agent trades the KRW/USD pool: it captures the spread when the pool drifts from the
  real rate and rebalances its inventory at a bounded cost. Operators steer it in Korean or
  English (trade size, frequency, risk appetite, target mix) and can ask why it did something.
- The limits are in the vault contract, not in the agent: rate freshness, per-trade and daily
  caps, a deviation guard, and a drawdown breaker. The agent can trade but cannot withdraw.

No regulated KRW stablecoin is live yet, so the demo uses a valueless test token (tKRW).
The KRW leg is one address in the configuration.

**What is built:** 6 contracts deployed on HSK Chain testnet, a Python agent, a dashboard and a
CLI; 50 Hardhat tests and 116 Python tests, plus 6 tests that run a full settlement on a local
chain. In chain mode every transaction the agent sends is listed with an explorer link.

**Links:**
- Repository: https://github.com/TEAM-PJ-LAB/hsk-horizon-hackathon-2026-wonway
- DoraHacks builds: https://dorahacks.io/build/52837 (AI Agent Trading), https://dorahacks.io/build/52848 (Agent Payments & A2A Settlement)
- Demo video: https://youtu.be/DcpSUCbOWSQ (46 s, live testnet run)
- Deployment (HSK Chain testnet, chain id 133):
  - FxDesk: https://testnet-explorer.hskchain.net/address/0x547457E7EFB89e0cD29A52a69e26526bC55EAC15
  - SettlementRegistry: https://testnet-explorer.hskchain.net/address/0x66b36850daB1149bEFE40216c025826037706379
  - DemoPool: https://testnet-explorer.hskchain.net/address/0xFF2d5A8D0dc0b35a749D19bB73436104B5010e5C
  - All addresses: https://github.com/TEAM-PJ-LAB/hsk-horizon-hackathon-2026-wonway/blob/main/deployments/133.json

**Team:** Team PJ. Bugeon Park (engineering), Woojin Jeong (product and pitch).
