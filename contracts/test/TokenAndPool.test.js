const { expect } = require("chai");
const { ethers } = require("hardhat");
const { loadFixture, time } = require("@nomicfoundation/hardhat-network-helpers");
const { usd, krw, DAY, deployFixture } = require("./helpers");

describe("TestToken", function () {
  it("exposes its metadata and custom decimals", async function () {
    const { tUSD, tKRW } = await loadFixture(deployFixture);
    expect(await tUSD.symbol()).to.equal("tUSD");
    expect(await tUSD.decimals()).to.equal(6);
    expect(await tKRW.symbol()).to.equal("tKRW");
    expect(await tKRW.decimals()).to.equal(18);
  });

  it("lets only the owner mint", async function () {
    const { tKRW, owner, other } = await loadFixture(deployFixture);
    await expect(tKRW.connect(other).mint(other.address, 1n))
      .to.be.revertedWithCustomError(tKRW, "OwnableUnauthorizedAccount")
      .withArgs(other.address);
    await tKRW.connect(owner).mint(other.address, krw(5));
    expect(await tKRW.balanceOf(other.address)).to.equal(krw(5));
  });

  it("rate-limits the public faucet to once per day per address", async function () {
    const { tKRW, other } = await loadFixture(deployFixture);
    await tKRW.connect(other).faucet();
    expect(await tKRW.balanceOf(other.address)).to.equal(krw(1_000_000));

    await expect(tKRW.connect(other).faucet()).to.be.revertedWithCustomError(tKRW, "FaucetCooldown");

    await time.increase(DAY);
    await tKRW.connect(other).faucet();
    expect(await tKRW.balanceOf(other.address)).to.equal(krw(2_000_000));
  });
});

describe("DemoPool", function () {
  it("quotes with the constant-product formula and a 0.30% fee", async function () {
    const { pool, tUSD } = await loadFixture(deployFixture);
    const amountIn = usd(1_000);
    const [r0, r1] = await pool.getReserves();
    const inWithFee = amountIn * 9970n;
    const expected = (inWithFee * r1) / (r0 * 10000n + inWithFee);
    expect(await pool.getAmountOut(tUSD.target, amountIn)).to.equal(expected);
  });

  it("swaps, moves reserves and pays the recipient", async function () {
    const { pool, tUSD, tKRW, owner, other } = await loadFixture(deployFixture);
    const amountIn = usd(1_000);
    const out = await pool.getAmountOut(tUSD.target, amountIn);
    await tUSD.approve(pool.target, amountIn);

    await expect(pool.swap(tUSD.target, amountIn, out, other.address))
      .to.emit(pool, "Swap")
      .withArgs(owner.address, tUSD.target, amountIn, out, other.address);

    expect(await tKRW.balanceOf(other.address)).to.equal(out);
    const [r0, r1] = await pool.getReserves();
    expect(r0).to.equal(usd(1_000_000) + amountIn);
    expect(r1).to.equal(krw(1_400_000_000) - out);
  });

  it("swaps in the other direction too", async function () {
    const { pool, tUSD, tKRW, other } = await loadFixture(deployFixture);
    const amountIn = krw(1_400_000);
    const out = await pool.getAmountOut(tKRW.target, amountIn);
    await tKRW.approve(pool.target, amountIn);
    await pool.swap(tKRW.target, amountIn, out, other.address);
    expect(await tUSD.balanceOf(other.address)).to.equal(out);
    // ~1,000 USD minus fee and price impact
    expect(out).to.be.lessThan(usd(1_000));
    expect(out).to.be.greaterThan(usd(990));
  });

  it("reverts when the output is below minOut", async function () {
    const { pool, tUSD, other } = await loadFixture(deployFixture);
    const amountIn = usd(1_000);
    const out = await pool.getAmountOut(tUSD.target, amountIn);
    await tUSD.approve(pool.target, amountIn);
    await expect(pool.swap(tUSD.target, amountIn, out + 1n, other.address))
      .to.be.revertedWithCustomError(pool, "InsufficientOutput")
      .withArgs(out, out + 1n);
  });

  it("rejects unknown tokens and zero amounts", async function () {
    const { pool, tUSD, other } = await loadFixture(deployFixture);
    await expect(pool.getAmountOut(other.address, 1n)).to.be.revertedWithCustomError(pool, "InvalidToken");
    await expect(pool.getAmountOut(tUSD.target, 0n)).to.be.revertedWithCustomError(pool, "ZeroAmount");
  });

  it("restricts liquidity management to the owner", async function () {
    const { pool, other, owner, tUSD } = await loadFixture(deployFixture);
    await expect(pool.connect(other).addLiquidity(1n, 1n)).to.be.revertedWithCustomError(
      pool,
      "OwnableUnauthorizedAccount"
    );
    await expect(pool.removeLiquidity(usd(2_000_000), 0n, owner.address)).to.be.revertedWithCustomError(
      pool,
      "InsufficientLiquidity"
    );
    const before = await tUSD.balanceOf(owner.address);
    await pool.removeLiquidity(usd(10), 0n, owner.address);
    expect(await tUSD.balanceOf(owner.address)).to.equal(before + usd(10));
  });

  it("refuses identical or zero token addresses at deployment", async function () {
    const { tUSD, owner } = await loadFixture(deployFixture);
    const DemoPool = await ethers.getContractFactory("DemoPool");
    await expect(DemoPool.deploy(tUSD.target, tUSD.target, owner.address)).to.be.revertedWithCustomError(
      DemoPool,
      "InvalidToken"
    );
  });
});

describe("DemoPoolAdapter", function () {
  it("rejects a token pair that is not the pool's pair", async function () {
    const { adapter, tUSD, other } = await loadFixture(deployFixture);
    await expect(
      adapter.swap(tUSD.target, other.address, 1n, 0n, other.address)
    ).to.be.revertedWithCustomError(adapter, "PairMismatch");
  });
});
