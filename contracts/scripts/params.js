// Constructor parameters of the WonWay stack, shared by deploy.js and verify.js so that the
// arguments sent to the explorer for verification are exactly the ones used at deployment.

const { ethers } = require("hardhat");

const usd = (n) => ethers.parseUnits(String(n), 6);
const krw = (n) => ethers.parseUnits(String(n), 18);

const TOKENS = {
  tUSD: { name: "WonWay Test USD", symbol: "tUSD", decimals: 6, initialSupply: usd(1_000) },
  tKRW: { name: "WonWay Test Korean Won", symbol: "tKRW", decimals: 18, initialSupply: krw(1_400_000) },
};

const DESK_LIMITS = {
  perTradeCapUsd: usd(10_000),
  dailyCapUsd: usd(200_000),
  maxDeviationBps: 100,
  maxRateJumpBps: 500,
  maxDrawdownBps: 200,
  maxRateAge: 900,
};

// Fully qualified names, needed because tUSD and tKRW share one bytecode.
const SOURCES = {
  tUSD: "contracts/TestToken.sol:TestToken",
  tKRW: "contracts/TestToken.sol:TestToken",
  DemoPool: "contracts/DemoPool.sol:DemoPool",
  DemoPoolAdapter: "contracts/adapters/DemoPoolAdapter.sol:DemoPoolAdapter",
  SettlementRegistry: "contracts/SettlementRegistry.sol:SettlementRegistry",
  FxDesk: "contracts/FxDesk.sol:FxDesk",
};

// Contracts added by scripts/hskswap.js when the venue moves to HSKSwap.
const VENUE_SOURCES = {
  UniV3Adapter: "contracts/adapters/UniV3Adapter.sol:UniV3Adapter",
};

const tokenArgs = (key, owner) => {
  const t = TOKENS[key];
  return [t.name, t.symbol, t.decimals, t.initialSupply, owner];
};

// Every contract's constructor arguments, given the fields of a deployments/<chainId>.json file.
function constructorArgs(d) {
  const c = d.contracts;
  const venue = d.hskswap ? { UniV3Adapter: [d.hskswap.router, d.hskswap.fee] } : {};
  return {
    ...venue,
    tUSD: tokenArgs("tUSD", d.deployer),
    tKRW: tokenArgs("tKRW", d.deployer),
    DemoPool: [c.tUSD, c.tKRW, d.deployer],
    DemoPoolAdapter: [c.DemoPool],
    SettlementRegistry: [d.deployer, d.attester],
    FxDesk: [d.deployer, c.tUSD, c.tKRW, c.SettlementRegistry, c.DemoPoolAdapter, d.operator, d.operator,
      ethers.parseUnits(d.initialRate, 18), DESK_LIMITS],
  };
}

module.exports = { usd, krw, TOKENS, DESK_LIMITS, SOURCES, VENUE_SOURCES, tokenArgs, constructorArgs };
