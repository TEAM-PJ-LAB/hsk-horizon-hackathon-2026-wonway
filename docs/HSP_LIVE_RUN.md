# First live HSP payment (QA gateway), 2 Dec 2026

One invoice settled end to end with the USD leg paid through HSP's QA gateway and the KRW leg on
HSK Chain testnet. Run from the team's allowlisted machine with `python -m wonway hsp-pay --usd 5`.
Every value below was read back from HSP's `query_payment`, Ethereum Sepolia and HSK Chain testnet.

## Result

| | |
| --- | --- |
| Invoice | INV-0001, 5.00 USD, seller agent "Hanbit Cosmetics (Busan)" |
| HSP merchant | Team PJ (`attribution_verified: true`) |
| HSP payment_request_id | `INV-0001-40cc62729c` |
| HSP flow_id | `264dd968-9218-478c-a165-adf211788230` |
| Payment protocol | x402 v2, EIP-3009 `transferWithAuthorization`, Circle test USDC on Ethereum Sepolia |
| Amount signed | 5,001,501 raw = 5.001501 USDC (5.00 USD at HSP's locked quote) |
| HSP status | `payment-included`: broadcast 23:14:50.9 KST, in a block 23:15:01.8 KST |
| KRW delivered | 6,624 tKRW at 1,324.80 KRW/USD (20 bps under the reference rate) |
| Total time | 79.5 s from terms review to KRW delivered, including the operator reading and confirming the payment |

## Transactions

**Ethereum Sepolia (USD leg, through HSP)**

- [0x719cc004…d028b9](https://sepolia.etherscan.io/tx/0x719cc004a1e8db2f6ba607863f192de96bdf9a21f738801427e89f85f8d028b9), block 12,257,184: USDC transfer of 5.001501 from the buyer agent's wallet `0xB95eeA721204118b34266B8822bB4cFa3f2eF76D` to the recipient `0xa968f6F237FfB6B54fA9dF7a810dF02Edd812028`, submitted by HSP's gateway (`0x85Afd346143690AFbEc392524A8bae1e9ea8f500`) with the buyer's signed authorization.

**HSK Chain testnet (record and KRW leg)**

| Step | Transaction | Block |
| --- | --- | --- |
| Seller agent registers the terms hash | [0x385fa7df…12f15d](https://testnet-explorer.hskchain.net/tx/0x385fa7dfcec89f9dcf6c2b71380104302a8ab73c6e724ee72557fc737e12f15d) | 36,517,094 |
| HSP payment attested in SettlementRegistry | [0x1bec9164…2a55ad](https://testnet-explorer.hskchain.net/tx/0x1bec916429484bd9dedcd84371aab1388f700d99a6306f795d65b0d6eb2a55ad) | 36,517,127 |
| Reference rate refreshed in FxDesk | [0xd5a59dcd…da5f66](https://testnet-explorer.hskchain.net/tx/0xd5a59dcd43af148b4dded80a037fc5eb0f772e28dc8d3ffa93bea4520bda5f66) | 36,517,130 |
| FX desk pays the seller in KRW | [0x2593ee56…b5871a](https://testnet-explorer.hskchain.net/tx/0x2593ee56dd1e8dcd600b97fd235f76c960e5d24bb11936b5b191686889b5871a) | 36,517,133 |

## Flow

1. Seller agent registers the terms hash on HSK Chain; buyer agent checks payee, amount and expiry against it.
2. Buyer agent builds the Cart Mandate from HSP's `get_chain_config` and calls `create_order` (merchant and recipient confirmed by the operator, one at a time).
3. `get_order`, then `prepare_payment`: HSP locks a 5-minute quote and returns the EIP-712 data.
4. The operator sees recipient, payer and the exact token amount and types `yes`; the wallet signs the EIP-712 data locally. The key never leaves the machine.
5. `finalize_payment` builds the Payment Mandate and JWT, `submit_payment` hands it to the HSP Gateway, `query_payment` is polled until the payment is in a block and attributed to Team PJ.
6. The orchestrator attests the payment in SettlementRegistry and the FX agent pays the seller in KRW from desk inventory.

The agent counts the payment as settled at `payment-included` for this run (`--settle-at`); it can
wait for `payment-safe` or `payment-finalized` instead.
