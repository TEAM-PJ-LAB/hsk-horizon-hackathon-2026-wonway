// Publishes the source code of every contract in deployments/<chainId>.json on the Blockscout
// explorer, so anyone can read the Solidity next to the deployed bytecode.
//
//   npm run verify:testnet     testnet-explorer.hskchain.net (no API key needed)
//   npm run verify:mainnet     hsk.blockscout.com (set BLOCKSCOUT_API_KEY, free at dev.blockscout.com)

const fs = require("fs");
const path = require("path");
const hre = require("hardhat");
const { constructorArgs, SOURCES } = require("./params");

async function main() {
  const { chainId } = await hre.ethers.provider.getNetwork();
  const file = path.join(__dirname, "..", "..", "deployments", `${chainId}.json`);
  if (!fs.existsSync(file)) throw new Error(`no deployment for chain ${chainId}: ${file}`);
  const deployment = JSON.parse(fs.readFileSync(file, "utf8"));
  const args = constructorArgs(deployment);

  console.log(`Network ${hre.network.name} (chain ${chainId}): verifying ${Object.keys(SOURCES).length} contracts`);
  const failed = [];
  for (const [name, contract] of Object.entries(SOURCES)) {
    const address = deployment.contracts[name];
    try {
      await hre.run("verify:verify", { address, contract, constructorArguments: args[name] });
      console.log(`  ${name.padEnd(20)} verified`);
    } catch (error) {
      if (/already verified/i.test(error.message)) {
        console.log(`  ${name.padEnd(20)} already verified`);
      } else {
        console.log(`  ${name.padEnd(20)} FAILED: ${error.message.split("\n")[0]}`);
        failed.push(name);
      }
    }
  }
  if (failed.length) throw new Error(`verification failed for ${failed.join(", ")}`);
}

main().catch((error) => {
  console.error(error.message);
  process.exitCode = 1;
});
