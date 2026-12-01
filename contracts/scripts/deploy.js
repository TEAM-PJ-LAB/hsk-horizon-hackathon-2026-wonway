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
const { usd, krw, DESK_LIMITS, tokenArgs } = require("./params");

// Deploys and seeds the stack; returns the deployments/<chainId>.json record without writing it.
async function deployStack({ env: source = process.env, log = console.log } = {}) {
  const env = (name, fallback) => (source[name] && source[name].trim()) || fallback;
  const [deployer] = await ethers.getSigners();
  if (!deployer) throw new Error("No deployer account: set DEPLOYER_PRIVATE_KEY in .env");
  const { chainId } = await ethers.provider.getNetwork();

  const operator = env("OPERATOR_ADDRESS", deployer.address);
  const attester = env("ATTESTER_ADDRESS", operator);
  const seller = env("SELLER_ADDRESS", deployer.address);
  const rateText = env("INITIAL_RATE", "1400");
  const rateE18 = ethers.parseUnits(rateText, 18);
  const seed = env("SEED_DEMO", "1") !== "0";

  log(`Network ${network.name} (chain ${chainId}), deployer ${deployer.address}`);
  const startBalance = await ethers.provider.getBalance(deployer.address);

  const deploy = async (name, args) => {
    const contract = await (await ethers.getContractFactory(name)).deploy(...args);
    await contract.waitForDeployment();
    log(`  ${name.padEnd(20)} ${contract.target}`);
    return contract;
  };
  const send = async (txPromise) => (await txPromise).wait();

  const tUSD = await deploy("TestToken", tokenArgs("tUSD", deployer.address));
  const tKRW = await deploy("TestToken", tokenArgs("tKRW", deployer.address));
  const pool = await deploy("DemoPool", [tUSD.target, tKRW.target, deployer.address]);
  const adapter = await deploy("DemoPoolAdapter", [pool.target]);
  const registry = await deploy("SettlementRegistry", [deployer.address, attester]);

  const limits = DESK_LIMITS;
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
    log(`  KYC gate on: ${kyc}`);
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
    log("  Seeded demo pool and desk inventory");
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
  return out;
}

async function main() {
  const out = await deployStack();
  const dir = path.join(__dirname, "..", "..", "deployments");
  fs.mkdirSync(dir, { recursive: true });
  const file = path.join(dir, `${out.chainId}.json`);
  fs.writeFileSync(file, JSON.stringify(out, null, 2) + "\n");
  console.log(`Gas spent: ${out.gasSpentNative} (native token). Addresses written to ${path.relative(process.cwd(), file)}`);
}

if (require.main === module) {
  main().catch((error) => {
    console.error(error);
    process.exitCode = 1;
  });
}

module.exports = { deployStack };
