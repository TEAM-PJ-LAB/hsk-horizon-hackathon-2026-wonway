const { ethers } = require("hardhat");
const { time } = require("@nomicfoundation/hardhat-network-helpers");

const usd = (n) => ethers.parseUnits(String(n), 6);
const krw = (n) => ethers.parseUnits(String(n), 18);
const rate = (n) => ethers.parseUnits(String(n), 18);

const DAY = 24 * 60 * 60;

const DEFAULT_LIMITS = {
  perTradeCapUsd: usd(10_000),
  dailyCapUsd: usd(50_000),
  maxDeviationBps: 100,
  maxRateJumpBps: 500,
  maxDrawdownBps: 200,
  maxRateAge: 900,
};

/**
 * Deploys the full stack on the in-process Hardhat network:
 * tUSD (6 decimals) / tKRW (18 decimals), a DemoPool seeded at 1,400 KRW per USD,
 * the registry and an FxDesk holding 100,000 tUSD + 140,000,000 tKRW.
 */
async function deployFixture() {
  // Pin the clock to 01:00 UTC so "same UTC day" assertions are deterministic.
  const now = await time.latest();
  await time.increaseTo((Math.floor(now / DAY) + 1) * DAY + 3600);

  const [owner, operator, updater, attester, seller, buyer, other] = await ethers.getSigners();

  const TestToken = await ethers.getContractFactory("TestToken");
  const tUSD = await TestToken.deploy("WonWay Test USD", "tUSD", 6, usd(1_000), owner.address);
  const tKRW = await TestToken.deploy("WonWay Test Korean Won", "tKRW", 18, krw(1_000_000), owner.address);

  const DemoPool = await ethers.getContractFactory("DemoPool");
  const pool = await DemoPool.deploy(tUSD.target, tKRW.target, owner.address);

  const DemoPoolAdapter = await ethers.getContractFactory("DemoPoolAdapter");
  const adapter = await DemoPoolAdapter.deploy(pool.target);

  const Registry = await ethers.getContractFactory("SettlementRegistry");
  const registry = await Registry.deploy(owner.address, attester.address);

  const FxDesk = await ethers.getContractFactory("FxDesk");
  const desk = await FxDesk.deploy(
    owner.address,
    tUSD.target,
    tKRW.target,
    registry.target,
    adapter.target,
    operator.address,
    updater.address,
    rate(1400),
    DEFAULT_LIMITS
  );
  await registry.setDesk(desk.target);

  // Owner float: pool liquidity + desk inventory + 100,000 tUSD / 100,000,000 tKRW spare for tests.
  await tUSD.mint(owner.address, usd(1_200_000));
  await tKRW.mint(owner.address, krw(1_640_000_000));

  // Pool liquidity: 1,000,000 tUSD / 1,400,000,000 tKRW.
  await tUSD.approve(pool.target, usd(1_000_000));
  await tKRW.approve(pool.target, krw(1_400_000_000));
  await pool.addLiquidity(usd(1_000_000), krw(1_400_000_000));

  // Desk inventory: 100,000 tUSD / 140,000,000 tKRW (NAV 200,000 USD).
  await tUSD.approve(desk.target, usd(100_000));
  await tKRW.approve(desk.target, krw(140_000_000));
  await desk.deposit(usd(100_000), krw(140_000_000));

  return { owner, operator, updater, attester, seller, buyer, other, tUSD, tKRW, pool, adapter, registry, desk };
}

/** Registers an invoice from `seller` and returns its id. */
async function registerInvoice(registry, seller, usdAmount, { nonce = 1, ttl = 3600, terms = "invoice-001" } = {}) {
  const termsHash = ethers.id(terms);
  const expiry = (await time.latest()) + ttl;
  const id = await registry.computeInvoiceId(seller.address, termsHash, nonce);
  await registry.connect(seller).registerInvoice(termsHash, usdAmount, expiry, nonce);
  return { id, termsHash, expiry };
}

module.exports = { usd, krw, rate, DAY, DEFAULT_LIMITS, deployFixture, registerInvoice };
