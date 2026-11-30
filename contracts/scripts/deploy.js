// Deploys the WonWay stack and writes the addresses to deployments/<chainId>.json.
//
//   npm run deploy:local     (needs `npm run node` in another terminal)
//   npm run deploy:testnet   (HSK Chain testnet, chain id 133)
//   npm run deploy:mainnet   (HSK Chain mainnet, chain id 177)
//
// Environment (see ../.env.example):
//   DEPLOYER_PRIVATE_KEY   deployer and owner (required on testnet/mainnet)
//   OPERATOR_ADDRESS       agent key allowed to trade and post rates (default: deployer)
//   ATTESTER_ADDRESS       settlement agent that attests HSP payments (default: operator)
//   SELLER_ADDRESS         demo seller funded with nothing, just recorded (default: deployer)
//   INITIAL_RATE           KRW per USD used for the pool and the desk (default: 1400)
//   KYC_SBT_ADDRESS        HSK Chain KYC SBT to gate sellers (default: gate off)
//   KYC_MIN_LEVEL          minimum KYC level when the gate is on (default: 1)
//   SEED_DEMO              "0" to deploy contracts only, without minting demo liquidity

const fs = require("fs");
const path = require("path");
const { ethers, network } = require("hardhat");

const env = (name, fallback) => (process.env[name] && process.env[name].trim()) || fallback;

async function main() {
  const [deployer] = await ethers.getSigners();
  if (!deployer) throw new Error("No deployer account: set DEPLOYER_PRIVATE_KEY in .env");
  const { chainId } = await ethers.provider.getNetwork();

  const operator = env("OPERATOR_ADDRESS", deployer.address);
  const attester = env("ATTESTER_ADDRESS", operator);
  const seller = env("SELLER_ADDRESS", deployer.address);
  const rateText = env("INITIAL_RATE", "1400");
  const rateE18 = ethers.parseUnits(rateText, 18);
  const seed = env("SEED_DEMO", "1") !== "0";

  const usd = (n) => ethers.parseUnits(String(n), 6);
  const krw = (n) => ethers.parseUnits(String(n), 18);

  console.log(`Network ${network.name} (chain ${chainId}), deployer ${deployer.address}`);
  const startBalance = await ethers.provider.getBalance(deployer.address);

  const deploy = async (name, args) => {
    const contract = await (await ethers.getContractFactory(name)).deploy(...args);
    await contract.waitForDeployment();
    console.log(`  ${name.padEnd(20)} ${contract.target}`);
    return contract;
  };
  const send = async (txPromise) => (await txPromise).wait();

  const tUSD = await deploy("TestToken", ["WonWay Test USD", "tUSD", 6, usd(1_000), deployer.address]);
  const tKRW = await deploy("TestToken", ["WonWay Test Korean Won", "tKRW", 18, krw(1_400_000), deployer.address]);
  const pool = await deploy("DemoPool", [tUSD.target, tKRW.target, deployer.address]);
  const adapter = await deploy("DemoPoolAdapter", [pool.target]);
  const registry = await deploy("SettlementRegistry", [deployer.address, attester]);

  const limits = {
    perTradeCapUsd: usd(10_000),
    dailyCapUsd: usd(200_000),
    maxDeviationBps: 100,
    maxRateJumpBps: 500,
    maxDrawdownBps: 200,
    maxRateAge: 900,
  };
  const desk = await deploy("FxDesk", [
    deployer.address,
    tUSD.target,
    tKRW.target,
    registry.target,
    adapter.target,
    operator,
    operator,
    rateE18,
    limits,
  ]);
  await send(registry.setDesk(desk.target));

  const kyc = env("KYC_SBT_ADDRESS", "");
  if (kyc) {
    await send(registry.setKyc(kyc, Number(env("KYC_MIN_LEVEL", "1"))));
    console.log(`  KYC gate on: ${kyc}`);
  }

  if (seed) {
    // Pool: 1,000,000 tUSD against the same value in tKRW. Desk: 100,000 tUSD + the same value in tKRW.
    const rate = BigInt(Math.round(Number(rateText)));
    const poolUsd = usd(1_000_000);
    const poolKrw = krw(1_000_000n * rate);
    const deskUsd = usd(100_000);
    const deskKrw = krw(100_000n * rate);
    await send(tUSD.mint(deployer.address, poolUsd + deskUsd));
    await send(tKRW.mint(deployer.address, poolKrw + deskKrw));
    await send(tUSD.approve(pool.target, poolUsd));
    await send(tKRW.approve(pool.target, poolKrw));
    await send(pool.addLiquidity(poolUsd, poolKrw));
    await send(tUSD.approve(desk.target, deskUsd));
    await send(tKRW.approve(desk.target, deskKrw));
    await send(desk.deposit(deskUsd, deskKrw));
    console.log("  Seeded demo pool and desk inventory");
  }

  const spent = startBalance - (await ethers.provider.getBalance(deployer.address));
  const out = {
    chainId: Number(chainId),
    network: network.name,
    deployedAt: new Date().toISOString(),
    deployer: deployer.address,
    operator,
    attester,
    seller,
    initialRate: rateText,
    venue: "demo-pool",
    gasSpentNative: ethers.formatEther(spent),
    contracts: {
      tUSD: tUSD.target,
      tKRW: tKRW.target,
      DemoPool: pool.target,
      DemoPoolAdapter: adapter.target,
      SettlementRegistry: registry.target,
      FxDesk: desk.target,
    },
  };
  const dir = path.join(__dirname, "..", "..", "deployments");
  fs.mkdirSync(dir, { recursive: true });
  const file = path.join(dir, `${chainId}.json`);
  fs.writeFileSync(file, JSON.stringify(out, null, 2) + "\n");
  console.log(`Gas spent: ${out.gasSpentNative} (native token). Addresses written to ${path.relative(process.cwd(), file)}`);
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
