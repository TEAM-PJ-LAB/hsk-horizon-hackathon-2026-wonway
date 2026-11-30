const { expect } = require("chai");
const { ethers } = require("hardhat");
const { loadFixture, time } = require("@nomicfoundation/hardhat-network-helpers");
const { usd, krw, rate, DAY, DEFAULT_LIMITS, deployFixture } = require("./helpers");

describe("FxDesk: configuration", function () {
  it("converts between USD and KRW at the reference rate across decimals", async function () {
    const { desk } = await loadFixture(deployFixture);
    expect(await desk.usdToKrwAtRef(usd(1))).to.equal(krw(1400));
    expect(await desk.krwToUsdAtRef(krw(1400))).to.equal(usd(1));
    expect(await desk.usdToKrwAtRef(usd(2_500))).to.equal(krw(3_500_000));
  });

  it("tracks NAV and the drawdown baseline after the initial deposit", async function () {
    const { desk } = await loadFixture(deployFixture);
    expect(await desk.navUsd()).to.equal(usd(200_000));
    expect(await desk.peakNavUsd()).to.equal(usd(200_000));
    expect(await desk.paused()).to.equal(false);
  });

  it("rejects limits outside the hard ceilings", async function () {
    const { desk } = await loadFixture(deployFixture);
    const bad = [
      { perTradeCapUsd: 0n },
      { dailyCapUsd: usd(1) },
      { maxDeviationBps: 1001 },
      { maxRateJumpBps: 0 },
      { maxRateJumpBps: 2001 },
      { maxDrawdownBps: 0 },
      { maxDrawdownBps: 5001 },
      { maxRateAge: 0 },
      { maxRateAge: DAY + 1 },
    ];
    for (const patch of bad) {
      await expect(desk.setLimits({ ...DEFAULT_LIMITS, ...patch })).to.be.revertedWithCustomError(
        desk,
        "InvalidLimits"
      );
    }
    await expect(desk.setLimits({ ...DEFAULT_LIMITS, perTradeCapUsd: usd(5_000) })).to.emit(desk, "LimitsUpdated");
    expect((await desk.limits()).perTradeCapUsd).to.equal(usd(5_000));
  });

  it("keeps every admin function owner-only", async function () {
    const { desk, operator, other } = await loadFixture(deployFixture);
    const asOp = desk.connect(operator);
    const unauthorized = "OwnableUnauthorizedAccount";
    await expect(asOp.setLimits(DEFAULT_LIMITS)).to.be.revertedWithCustomError(desk, unauthorized);
    await expect(asOp.setAdapter(other.address)).to.be.revertedWithCustomError(desk, unauthorized);
    await expect(asOp.setOperator(other.address)).to.be.revertedWithCustomError(desk, unauthorized);
    await expect(asOp.setRateUpdater(other.address)).to.be.revertedWithCustomError(desk, unauthorized);
    await expect(asOp.forceSetRate(rate(1))).to.be.revertedWithCustomError(desk, unauthorized);
    await expect(asOp.deposit(1n, 0n)).to.be.revertedWithCustomError(desk, unauthorized);
    await expect(asOp.withdraw(1n, 0n, other.address)).to.be.revertedWithCustomError(desk, unauthorized);
    await expect(asOp.unpause()).to.be.revertedWithCustomError(desk, unauthorized);
    await expect(asOp.resetPeak()).to.be.revertedWithCustomError(desk, unauthorized);
  });

  it("refuses zero addresses and a zero rate at deployment", async function () {
    const { owner, tUSD, tKRW, registry, adapter, operator, updater } = await loadFixture(deployFixture);
    const FxDesk = await ethers.getContractFactory("FxDesk");
    await expect(
      FxDesk.deploy(owner.address, ethers.ZeroAddress, tKRW.target, registry.target, adapter.target,
        operator.address, updater.address, rate(1400), DEFAULT_LIMITS)
    ).to.be.revertedWithCustomError(FxDesk, "ZeroAddress");
    await expect(
      FxDesk.deploy(owner.address, tUSD.target, tKRW.target, registry.target, adapter.target,
        operator.address, updater.address, 0n, DEFAULT_LIMITS)
    ).to.be.revertedWithCustomError(FxDesk, "InvalidRate");
  });
});

describe("FxDesk: reference rate", function () {
  it("accepts updates from the rate updater within the jump guard", async function () {
    const { desk, updater } = await loadFixture(deployFixture);
    await expect(desk.connect(updater).updateRate(rate(1410)))
      .to.emit(desk, "RateUpdated")
      .withArgs(rate(1400), rate(1410), updater.address);
    expect(await desk.refRateE18()).to.equal(rate(1410));
    expect(await desk.refRateUpdatedAt()).to.equal(await time.latest());
  });

  it("rejects jumps beyond maxRateJumpBps, zero rates and other senders", async function () {
    const { desk, updater, other } = await loadFixture(deployFixture);
    // 5% of 1400 = 70 → 1470 is the largest allowed step
    await desk.connect(updater).updateRate(rate(1470));
    await expect(desk.connect(updater).updateRate(rate(1470 + 74)))
      .to.be.revertedWithCustomError(desk, "RateJumpTooLarge")
      .withArgs(rate(1470), rate(1544));
    await expect(desk.connect(updater).updateRate(0n)).to.be.revertedWithCustomError(desk, "InvalidRate");
    await expect(desk.connect(other).updateRate(rate(1400))).to.be.revertedWithCustomError(desk, "NotRateUpdater");
  });

  it("lets the owner override the rate without the jump guard", async function () {
    const { desk } = await loadFixture(deployFixture);
    await desk.forceSetRate(rate(2000));
    expect(await desk.refRateE18()).to.equal(rate(2000));
    await expect(desk.forceSetRate(0n)).to.be.revertedWithCustomError(desk, "InvalidRate");
  });

  it("blocks trading on a stale rate until it is refreshed", async function () {
    const { desk, operator, updater } = await loadFixture(deployFixture);
    await time.increase(901);
    await expect(desk.connect(operator).swap(true, usd(1_000), 0n)).to.be.revertedWithCustomError(desk, "StaleRate");
    await desk.connect(updater).updateRate(rate(1400));
    const floor = await desk.guardFloor(true, usd(1_000));
    await expect(desk.connect(operator).swap(true, usd(1_000), floor)).to.emit(desk, "Swapped");
  });
});

describe("FxDesk: trading limits", function () {
  it("swaps USD to KRW for the operator and reports the reference output", async function () {
    const { desk, operator, tUSD, tKRW, pool } = await loadFixture(deployFixture);
    const amountIn = usd(1_000);
    const expectedOut = await pool.getAmountOut(tUSD.target, amountIn);
    const floor = await desk.guardFloor(true, amountIn);
    expect(floor).to.equal(krw(1_386_000)); // 1,400,000 KRW minus the 1% guard

    await expect(desk.connect(operator).swap(true, amountIn, floor))
      .to.emit(desk, "Swapped")
      .withArgs(true, amountIn, expectedOut, krw(1_400_000), rate(1400));

    expect(await tUSD.balanceOf(desk.target)).to.equal(usd(99_000));
    expect(await tKRW.balanceOf(desk.target)).to.equal(krw(140_000_000) + expectedOut);
    expect(await tUSD.allowance(desk.target, await desk.adapter())).to.equal(0n);
  });

  it("swaps KRW to USD and counts the USD value against the daily cap", async function () {
    const { desk, operator, tUSD, tKRW, pool } = await loadFixture(deployFixture);
    const amountIn = krw(1_400_000);
    const expectedOut = await pool.getAmountOut(tKRW.target, amountIn);
    const floor = await desk.guardFloor(false, amountIn);
    await desk.connect(operator).swap(false, amountIn, floor);
    expect(await tUSD.balanceOf(desk.target)).to.equal(usd(100_000) + expectedOut);
    expect(await desk.volumeUsdToday()).to.equal(usd(1_000));
    expect(await desk.remainingDailyUsd()).to.equal(usd(49_000));
  });

  it("only lets the operator trade", async function () {
    const { desk, owner, other } = await loadFixture(deployFixture);
    await expect(desk.connect(other).swap(true, usd(1), 0n)).to.be.revertedWithCustomError(desk, "NotOperator");
    await expect(desk.connect(owner).swap(true, usd(1), 0n)).to.be.revertedWithCustomError(desk, "NotOperator");
  });

  it("enforces the per-trade cap and rejects zero-size trades", async function () {
    const { desk, operator } = await loadFixture(deployFixture);
    await expect(desk.connect(operator).swap(true, usd(10_001), 0n))
      .to.be.revertedWithCustomError(desk, "PerTradeCapExceeded")
      .withArgs(usd(10_001), usd(10_000));
    await expect(desk.connect(operator).swap(true, 0n, 0n)).to.be.revertedWithCustomError(desk, "ZeroAmount");
  });

  it("enforces the daily cap and resets it on the next UTC day", async function () {
    const { desk, operator, updater } = await loadFixture(deployFixture);
    await desk.setLimits({ ...DEFAULT_LIMITS, perTradeCapUsd: usd(1_000), dailyCapUsd: usd(1_500) });
    const trade = async () => desk.connect(operator).swap(true, usd(500), await desk.guardFloor(true, usd(500)));

    await trade();
    await trade();
    await trade();
    await expect(trade())
      .to.be.revertedWithCustomError(desk, "DailyCapExceeded")
      .withArgs(usd(1_500), usd(500), usd(1_500));
    expect(await desk.remainingDailyUsd()).to.equal(0n);

    await time.increase(DAY);
    await desk.connect(updater).updateRate(rate(1400));
    expect(await desk.remainingDailyUsd()).to.equal(usd(1_500));
    await trade();
    expect(await desk.volumeUsdToday()).to.equal(usd(500));
  });

  it("rejects a minOut looser than the deviation guard", async function () {
    const { desk, operator } = await loadFixture(deployFixture);
    const floor = await desk.guardFloor(true, usd(1_000));
    await expect(desk.connect(operator).swap(true, usd(1_000), floor - 1n))
      .to.be.revertedWithCustomError(desk, "MinOutBelowGuard")
      .withArgs(floor - 1n, floor);
  });

  it("cannot execute when the venue price is worse than the guard allows", async function () {
    const { desk, operator, pool } = await loadFixture(deployFixture);
    // 10,000 USD moves this pool by ~1.3%, beyond the 1% guard.
    const floor = await desk.guardFloor(true, usd(10_000));
    await expect(desk.connect(operator).swap(true, usd(10_000), floor)).to.be.revertedWithCustomError(
      pool,
      "InsufficientOutput"
    );
  });

  it("measures the delivered amount instead of trusting the adapter", async function () {
    const { desk, operator, tKRW } = await loadFixture(deployFixture);
    const Bad = await ethers.getContractFactory("ShortChangeAdapter");
    const bad = await Bad.deploy();
    await tKRW.mint(bad.target, krw(10_000_000));
    await desk.setAdapter(bad.target);

    const floor = await desk.guardFloor(true, usd(1_000));
    await expect(desk.connect(operator).swap(true, usd(1_000), floor))
      .to.be.revertedWithCustomError(desk, "InsufficientOutput")
      .withArgs(floor - 1n, floor);
  });

  it("lets the operator pause but only the owner unpause", async function () {
    const { desk, operator, other } = await loadFixture(deployFixture);
    await expect(desk.connect(other).pause()).to.be.revertedWithCustomError(desk, "NotOperator");
    await expect(desk.connect(operator).pause()).to.emit(desk, "Paused").withArgs(operator.address);
    await expect(desk.connect(operator).swap(true, usd(1), 0n)).to.be.revertedWithCustomError(desk, "IsPaused");
    await expect(desk.unpause()).to.emit(desk, "Unpaused");
    expect(await desk.paused()).to.equal(false);
  });
});

describe("FxDesk: NAV, profit and the drawdown breaker", function () {
  it("grows NAV when it buys KRW below the reference rate", async function () {
    const { desk, operator } = await loadFixture(deployFixture);
    // Reference says 1 USD = 1,380 KRW while the pool still sells ~1,400 KRW per USD.
    await desk.forceSetRate(rate(1380));
    const navBefore = await desk.navUsd();
    const amountIn = usd(1_000);
    await desk.connect(operator).swap(true, amountIn, await desk.guardFloor(true, amountIn));
    const navAfter = await desk.navUsd();
    expect(navAfter).to.be.greaterThan(navBefore);
    expect(await desk.peakNavUsd()).to.equal(navAfter);
    expect(await desk.paused()).to.equal(false);
  });

  it("pauses itself when NAV falls more than maxDrawdownBps below the peak", async function () {
    const { desk, operator } = await loadFixture(deployFixture);
    // KRW weakens 1400 → 1500: the KRW inventory loses ~6.7% of its USD value,
    // NAV drops from 200,000 to ~193,333 USD (3.3% > the 2% limit).
    await desk.forceSetRate(rate(1500));
    const amountIn = krw(1_400_000);
    const floor = await desk.guardFloor(false, amountIn);

    await expect(desk.connect(operator).swap(false, amountIn, floor)).to.emit(desk, "DrawdownBreakerTripped");
    expect(await desk.paused()).to.equal(true);
    await expect(desk.connect(operator).swap(false, amountIn, floor)).to.be.revertedWithCustomError(desk, "IsPaused");

    // The owner reviews, re-baselines and restarts.
    await expect(desk.resetPeak()).to.emit(desk, "PeakReset");
    await desk.unpause();
    await expect(desk.connect(operator).swap(false, amountIn, floor)).to.emit(desk, "Swapped");
    expect(await desk.paused()).to.equal(false);
  });

  it("adjusts the baseline on deposits and withdrawals", async function () {
    const { desk, owner, operator, tUSD, tKRW } = await loadFixture(deployFixture);
    await tUSD.approve(desk.target, usd(1_000));
    await expect(desk.deposit(usd(1_000), 0n)).to.emit(desk, "Deposited").withArgs(usd(1_000), 0n);
    expect(await desk.peakNavUsd()).to.equal(usd(201_000));

    const before = await tKRW.balanceOf(owner.address);
    await expect(desk.withdraw(usd(1_000), krw(1_400_000), owner.address)).to.emit(desk, "Withdrawn");
    expect(await tKRW.balanceOf(owner.address)).to.equal(before + krw(1_400_000));
    expect(await desk.peakNavUsd()).to.equal(usd(199_000));
    expect(await desk.navUsd()).to.equal(usd(199_000));

    // A withdrawal is not a loss: the next trade must not trip the breaker.
    await desk.connect(operator).swap(true, usd(1_000), await desk.guardFloor(true, usd(1_000)));
    expect(await desk.paused()).to.equal(false);

    await expect(desk.withdraw(0n, 0n, owner.address)).to.be.revertedWithCustomError(desk, "ZeroAmount");
    await expect(desk.withdraw(1n, 0n, ethers.ZeroAddress)).to.be.revertedWithCustomError(desk, "ZeroAddress");
    await expect(desk.deposit(0n, 0n)).to.be.revertedWithCustomError(desk, "ZeroAmount");
  });
});

describe("FxDesk: Uniswap-V3-style venue", function () {
  it("trades through a SwapRouter02-compatible router with the configured fee tier", async function () {
    const { desk, operator, pool, tUSD } = await loadFixture(deployFixture);
    const Router = await ethers.getContractFactory("MockSwapRouter02");
    const router = await Router.deploy(pool.target);
    const UniV3Adapter = await ethers.getContractFactory("UniV3Adapter");
    const v3 = await UniV3Adapter.deploy(router.target, 3000);
    await expect(desk.setAdapter(v3.target)).to.emit(desk, "AdapterSet").withArgs(v3.target);

    const amountIn = usd(1_000);
    const expectedOut = await pool.getAmountOut(tUSD.target, amountIn);
    await expect(desk.connect(operator).swap(true, amountIn, await desk.guardFloor(true, amountIn)))
      .to.emit(desk, "Swapped")
      .withArgs(true, amountIn, expectedOut, krw(1_400_000), rate(1400));
    expect(await router.lastFee()).to.equal(3000);
  });
});
