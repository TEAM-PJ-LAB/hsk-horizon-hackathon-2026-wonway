# DoraHacks submission text

**Project name:** WonWay

**One-liner:**
Two companies' AI agents settle a cross-border invoice in seconds: paid in USD through HSP, delivered in KRW by an AI FX desk whose limits live on HSK Chain.

**Tracks:** AI Agent Trading; Agent Payments & A2A Settlement

**Tags:** AI Agent, DeFi, PayFi, Stablecoin, FX, HSP, HSK Chain

**Description:**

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

**What is built:** 6 contracts, a Python agent, a dashboard and a CLI; 47 Hardhat tests and
110 Python tests, plus a full settlement verified on a local chain.

**Links:**
- Repository: https://github.com/TEAM-PJ-LAB/hsk-horizon-hackathon-2026-wonway
- Demo video: (add link)
- Deployment: (add HSK Chain explorer links after `npm run deploy:testnet`)

**Team:** Team PJ. Bugeon Park (engineering), Woojin Jeong (product and pitch).
