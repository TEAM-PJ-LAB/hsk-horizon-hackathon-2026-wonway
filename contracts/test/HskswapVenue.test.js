const { expect } = require("chai");
const { ethers } = require("hardhat");
const { deployStack } = require("../scripts/deploy");
const { setupHskswapVenue, poolPrice, tickRange, isqrt } = require("../scripts/hskswap");
const { constructorArgs, VENUE_SOURCES } = require("../scripts/params");

const usd = (n) => ethers.parseUnits(String(n), 6);
const rateE18 = (n) => ethers.parseUnits(String(n), 18);
const quiet = () => {};
const Q96 = 2n ** 96n;

const QUOTER_ABI = [
  "function quoteExactInputSingle((address tokenIn, address tokenOut, uint256 amountIn, uint24 fee, uint160 sqrtPriceLimitX96) params) returns (uint256 amountOut, uint160 sqrtPriceX96After, uint32 initializedTicksCrossed, uint256 gasEstimate)",
];
const POOL_ABI = [
  "function slot0() view returns (uint160 sqrtPriceX96, int24 tick, uint16, uint16, uint16, uint8, bool)",
  "function liquidity() view returns (uint128)",
];

// KRW per USD implied by a pool's sqrtPriceX96 (tKRW is token0 or token1 depending on addresses).
function krwPerUsd(sqrtPriceX96, krwIsToken0) {
  const p = (Number(sqrtPriceX96) / Number(Q96)) ** 2; // token1 per token0, raw units
  return krwIsToken0 ? 1 / (p * 1e12) : p / 1e12;
}

// Uniswap V3 runs on a local chain from the official npm artifacts, then the same script that
// runs on HSK Chain moves the desk onto it.
async function hskswapFixture(env = {}) {
  const deployment = await deployStack({ env: { INITIAL_RATE: "1400" }, log: quiet });
  const out = await setupHskswapVenue({ deployment, env: { POOL_RATE: "1400", ...env }, log: quiet });
  const [owner] = await ethers.getSigners();
  const desk = await ethers.getContractAt("FxDesk", out.contracts.FxDesk);
  const pool = new ethers.Contract(out.hskswap.pool, POOL_ABI, owner);
  const quoter = new ethers.Contract(out.hskswap.quoter, QUOTER_ABI, owner);
  const krwIsToken0 = BigInt(out.contracts.tKRW) < BigInt(out.contracts.tUSD);
  return { deployment, out, owner, desk, pool, quoter, krwIsToken0 };
}

describe("HSKSwap venue (scripts/hskswap.js against a real Uniswap V3 deployment)", function () {
  it("creates the pool at the start rate, seeds a position and points FxDesk at the new adapter", async function () {
    const { out, desk, pool, krwIsToken0 } = await hskswapFixture();
    expect(out.venue).to.equal("hskswap");
    expect(await desk.adapter()).to.equal(out.contracts.UniV3Adapter);
    expect(out.contracts.DemoPool).to.be.a("string"); // the old venue stays recorded
    const slot = await pool.slot0();
    expect(krwPerUsd(slot.sqrtPriceX96, krwIsToken0)).to.be.closeTo(1400, 1e-6);
    expect(await pool.liquidity()).to.equal(BigInt(out.hskswap.liquidity));
    expect(out.hskswap.tickLower).to.be.below(Number(slot.tick));
    expect(out.hskswap.tickUpper).to.be.above(Number(slot.tick));
    expect(out.hskswap.tickLower % 10).to.equal(0); // fee 500 -> tick spacing 10
  });

  it("fills a desk swap at exactly the QuoterV2 price and moves the pool price", async function () {
    const { out, owner, desk, pool, quoter, krwIsToken0 } = await hskswapFixture();
    const tKRW = await ethers.getContractAt("TestToken", out.contracts.tKRW);
    const amountIn = usd(5_000);
    const quoted = await quoter.quoteExactInputSingle.staticCall({
      tokenIn: out.contracts.tUSD, tokenOut: out.contracts.tKRW, amountIn, fee: 500, sqrtPriceLimitX96: 0,
    });
    const before = await tKRW.balanceOf(desk.target);
    await expect(desk.connect(owner).swap(true, amountIn, await desk.guardFloor(true, amountIn)))
      .to.emit(desk, "Swapped")
      .withArgs(true, amountIn, quoted.amountOut, (v) => v > 0n, rateE18(1400));
    expect((await tKRW.balanceOf(desk.target)) - before).to.equal(quoted.amountOut);
    // Selling USD into the pool makes USD cheaper there.
    expect(krwPerUsd((await pool.slot0()).sqrtPriceX96, krwIsToken0)).to.be.below(1400);
  });

  it("keeps FxDesk's deviation guard in force on HSKSwap", async function () {
    const { owner, desk } = await hskswapFixture();
    // Reference 1,500 KRW/USD while the pool pays about 1,400: 6.7% worse than the 1% guard allows.
    await desk.forceSetRate(rateE18(1500));
    const amountIn = usd(1_000);
    await expect(desk.connect(owner).swap(true, amountIn, 0)).to.be.revertedWithCustomError(desk, "MinOutBelowGuard");
    await expect(desk.connect(owner).swap(true, amountIn, await desk.guardFloor(true, amountIn))).to.be.reverted;
  });

  it("is safe to run twice: same pool, position and adapter, no new transactions", async function () {
    const { out } = await hskswapFixture();
    const blockBefore = await ethers.provider.getBlockNumber();
    const again = await setupHskswapVenue({ deployment: out, env: { POOL_RATE: "1400" }, log: quiet });
    expect(await ethers.provider.getBlockNumber()).to.equal(blockBefore);
    for (const key of ["pool", "positionId", "router", "quoter", "startRate", "setupAt"]) {
      expect(again.hskswap[key], key).to.equal(out.hskswap[key]);
    }
    expect(again.contracts.UniV3Adapter).to.equal(out.contracts.UniV3Adapter);
  });

  it("gives verify.js the adapter's real constructor arguments", async function () {
    const { out } = await hskswapFixture();
    const args = constructorArgs(out);
    const factory = await ethers.getContractFactory(VENUE_SOURCES.UniV3Adapter);
    const expected = (await factory.getDeployTransaction(...args.UniV3Adapter)).data;
    let found = null;
    for (let n = await ethers.provider.getBlockNumber(); n >= 0 && !found; n--) {
      const block = await ethers.provider.getBlock(n, true);
      for (const tx of block.prefetchedTransactions) {
        if (tx.to !== null) continue;
        const receipt = await ethers.provider.getTransactionReceipt(tx.hash);
        if (receipt.contractAddress === out.contracts.UniV3Adapter) found = tx.data;
      }
    }
    expect(found).to.equal(expected);
  });

  it("refuses to run against a desk it does not own or a mismatched chain", async function () {
    const deployment = await deployStack({ env: { INITIAL_RATE: "1400" }, log: quiet });
    await expect(setupHskswapVenue({ deployment: { ...deployment, chainId: 133 }, env: {}, log: quiet }))
      .to.be.rejectedWith(/chain 31337 but the deployment is for chain 133/);
    const [, stranger] = await ethers.getSigners();
    const desk = await ethers.getContractAt("FxDesk", deployment.contracts.FxDesk);
    await desk.transferOwnership(stranger.address);
    await expect(setupHskswapVenue({ deployment, env: {}, log: quiet })).to.be.rejectedWith(/FxDesk owner is not/);
  });
});

describe("HSKSwap price math", function () {
  it("isqrt is exact", function () {
    for (const n of [0n, 1n, 2n, 3n, 4n, 15n, 16n, 17n, 2n ** 192n, 2n ** 255n - 1n]) {
      const r = isqrt(n);
      expect(r * r <= n && (r + 1n) * (r + 1n) > n, n.toString()).to.equal(true);
    }
  });

  it("encodes a KRW/USD rate as sqrtPriceX96 for either token order", function () {
    for (const krwIsToken0 of [true, false]) {
      const { sqrtPriceX96 } = poolPrice("1330.89", krwIsToken0, 6, 18);
      expect(krwPerUsd(sqrtPriceX96, krwIsToken0)).to.be.closeTo(1330.89, 1e-6);
    }
  });

  it("puts the start price inside an aligned tick range", function () {
    const { price } = poolPrice("1400", true, 6, 18);
    const tick = Math.log(price) / Math.log(1.0001);
    const [lower, upper] = tickRange(price, 2000, 10);
    expect(lower % 10).to.equal(0);
    expect(upper % 10).to.equal(0);
    expect(lower).to.be.below(tick);
    expect(upper).to.be.above(tick);
    // ±20% in price is about ±2,231 / 1,823 ticks.
    expect(tick - lower).to.be.closeTo(2231, 11);
    expect(upper - tick).to.be.closeTo(1823, 11);
  });
});
