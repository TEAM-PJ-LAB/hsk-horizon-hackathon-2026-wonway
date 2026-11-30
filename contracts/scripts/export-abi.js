// Copies the ABIs the Python agent needs into agent/wonway/abi/ (run after `npm run compile`).
const fs = require("fs");
const path = require("path");
const hre = require("hardhat");

const CONTRACTS = ["FxDesk", "SettlementRegistry", "DemoPool", "TestToken"];

async function main() {
  const outDir = path.join(__dirname, "..", "..", "agent", "wonway", "abi");
  fs.mkdirSync(outDir, { recursive: true });
  for (const name of CONTRACTS) {
    const artifact = await hre.artifacts.readArtifact(name);
    fs.writeFileSync(path.join(outDir, `${name}.json`), JSON.stringify(artifact.abi, null, 2) + "\n");
    console.log(`exported ${name} (${artifact.abi.length} entries)`);
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
