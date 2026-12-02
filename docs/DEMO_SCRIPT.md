# Demo video script (about 2 minutes 30 seconds)

Record the dashboard (`python -m wonway serve`, then open http://127.0.0.1:8000) at 1080p.
Narration is in the right-hand column. Keep the cursor still while speaking.

| Time | On screen | Narration |
| --- | --- | --- |
| 0:00 | Title card: "WonWay: agent-to-agent KRW trade settlement on HSK Chain" | A Korean exporter ships goods to Hong Kong. Today the payment collects fees at several banks, and the FX margin is not quoted up front. WonWay lets the two companies' AI agents settle it in seconds. |
| 0:15 | Dashboard overview. Point at reference rate, pool rate, desk NAV | This is WonWay's FX desk. It holds US dollar and Korean won inventory in a vault contract on HSK Chain, and tracks the real won-dollar rate against the on-chain pool. |
| 0:30 | Click **Settle new invoice** with 20000 | The seller's agent registers a 20,000 dollar invoice on-chain. The buyer's agent checks the terms against that record, builds an HSP Payment Mandate and pays in a dollar stablecoin. |
| 0:45 | Invoice row turns "settled". Point at KRW delivered, rate, cost, time | The seller receives 27.9 million won at 1,397.2, twenty basis points from the real rate. Every step is on-chain: invoice, payment attestation, delivery. |
| 1:00 | Terminal: `python -m wonway demo`, highlight step 2 | If the payment address is swapped along the way, the buyer's agent sees that the terms no longer match the hash on-chain and refuses. No money moves. |
| 1:15 | Dashboard: type 1385 in the rate box, **Set rate**, then **Run tick** | Now the won strengthens. The pool is mispriced. The agent computes the optimal trade, checks it against its limits and captures the spread. |
| 1:30 | Journal: point at the trade row and its reason | Every decision is in the journal with its reason, including the trades it refuses. |
| 1:40 | Chat: type `거래 크기 3000달러`, then `보수적으로`, then `why` | The operator steers the agent in Korean or English: trade size, frequency, risk appetite. Chat can tighten the agent, but it can never loosen what the contract enforces. |
| 2:00 | Show `FxDesk.sol` limits section in the editor | Those limits live in the vault: rate freshness, per-trade and daily caps, a deviation guard and a drawdown breaker. The agent can trade, but it cannot withdraw. |
| 2:15 | Terminal: test run ending in "59 passing" and "118 passed" | 188 automated tests cover the contracts and the agent, including a full settlement on a local chain and the HSKSwap setup on Uniswap V3. |
| 2:25 | Closing card: repo URL, "Team PJ" | Korea is opening the door to won stablecoins. WonWay is the settlement rail agents will need when they arrive. |

## Before recording

1. `cd agent && python -m wonway serve`, open the dashboard, zoom the browser to 110%.
2. In another terminal, have `python -m wonway demo` ready to run.
3. Run the tests once so the results are on screen for the 2:15 shot.

## Second take on HSK Chain testnet (recommended)

The contracts are live on testnet (see the README). This take shows the same product with real
transactions and replaces the 0:30 to 1:30 shots.

1. Once: `cd contracts && npm run rate:testnet` so the desk uses today's USD/KRW rate.
2. Start the screen recording first, then `cd agent && python -m wonway serve --mode chain`.
   A freshly opened HSKSwap pool pays about 1,400 KRW per USD, so within the first ticks (every 15 s) the
   agent trades it toward the real rate. Capture those trades in the journal. This happens once:
   after the pool has converged, the agent trades again only when the market rate moves.
3. Point at the "On-chain activity" panel and open one swap in the explorer.
4. Settle a 20,000 USD invoice, then click its "register", "attest" and "fill" links in the
   invoice row to show each step on the explorer.
5. Say it plainly: the USD leg runs on a local stand-in for HSP until the HSP QA allowlist is
   approved; every KRW leg and every record is on HSK Chain.
