// Owner action: set the desk's reference rate directly (FxDesk.forceSetRate).
//
// The agent may only move the rate by maxRateJumpBps per update. When the market has moved
// further than that since the last update (or since deployment), the owner confirms the new
// rate here once and the agent carries on from it.
//
//   npm run rate:testnet                  today's USD/KRW from Frankfurter (falls back to open.er-api)
//   RATE=1330.89 npm run rate:testnet     an explicit rate in KRW per USD
//   npm run rate:local | rate:mainnet

const fs = require("fs");
const path = require("path");
const { ethers, network } = require("hardhat");

const SOURCES = [
  ["frankfurter", "https://api.frankfurter.app/latest?from=USD&to=KRW", (j) => j.rates.KRW],
  ["open-er-api", "https://open.er-api.com/v6/latest/USD", (j) => j.rates.KRW],
];

async function liveRate() {
  const errors = [];
  for (const [name, url, pick] of SOURCES) {
    try {
      const res = await fetch(url, { signal: AbortSignal.timeout(10_000) });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      return { rate: String(pick(await res.json())), source: name };
    } catch (error) {
      errors.push(`${name}: ${error.message}`);
    }
  }
  throw new Error(`no live rate (${errors.join("; ")}); pass RATE=<KRW per USD>`);
}

async function main() {
  const { chainId } = await ethers.provider.getNetwork();
  const file = path.join(__dirname, "..", "..", "deployments", `${chainId}.json`);
  if (!fs.existsSync(file)) throw new Error(`no deployment for chain ${chainId}: ${file}`);
  const deployment = JSON.parse(fs.readFileSync(file, "utf8"));

  const [owner] = await ethers.getSigners();
  const desk = await ethers.getContractAt("FxDesk", deployment.contracts.FxDesk, owner);
  if ((await desk.owner()) !== owner.address) throw new Error(`${owner.address} is not the desk owner`);

  const given = (process.env.RATE || "").trim();
  const { rate, source } = given ? { rate: given, source: "RATE" } : await liveRate();
  const value = Number(rate);
  if (!(value > 100 && value < 10_000)) throw new Error(`implausible KRW per USD rate: ${rate}`);

  const newRate = ethers.parseUnits(rate, 18);
  const oldRate = await desk.refRateE18();
  const moveBps = Number(((newRate > oldRate ? newRate - oldRate : oldRate - newRate) * 10_000n) / oldRate);
  const jumpBps = Number((await desk.limits()).maxRateJumpBps);

  console.log(`Network ${network.name} (chain ${chainId}), desk ${deployment.contracts.FxDesk}`);
  console.log(`  current ${ethers.formatUnits(oldRate, 18)} KRW/USD -> new ${rate} (${source}), move ${moveBps} bps, agent jump limit ${jumpBps} bps`);
  const receipt = await (await desk.forceSetRate(newRate)).wait();
  console.log(`  set in block ${receipt.blockNumber}, tx ${receipt.hash}`);
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
