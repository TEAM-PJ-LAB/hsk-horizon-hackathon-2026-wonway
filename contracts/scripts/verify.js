// Publishes the source code of every contract in deployments/<chainId>.json on the Blockscout
// explorer, so anyone can read the Solidity next to the deployed bytecode.
//
//   npm run verify:testnet     testnet-explorer.hskchain.net (no API key needed)
//   npm run verify:mainnet     hsk.blockscout.com (set BLOCKSCOUT_API_KEY, free at dev.blockscout.com)
//
// The testnet explorer rejects requests over ~100 KB (HTTP 413). FxDesk's sources with their
// OpenZeppelin imports are 161 KB, so when the explorer refuses the size this retries with the
// library comments removed (scripts/compact-sources.js), which verifies as a partial match.

const fs = require("fs");
const path = require("path");
const hre = require("hardhat");
const { Etherscan } = require("@nomicfoundation/hardhat-verify/etherscan");
const { constructorArgs, SOURCES, VENUE_SOURCES } = require("./params");
const { compactInput } = require("./compact-sources");

const TOO_LARGE = /413|Request Entity Too Large|Unexpected token '<'/i;

async function verifyCompact(address, fqn, args) {
  const chain = hre.config.etherscan.customChains.find((c) => c.network === hre.network.name);
  const keys = hre.config.etherscan.apiKey;
  const apiKey = typeof keys === "string" ? keys : keys[hre.network.name];
  const explorer = new Etherscan(apiKey, chain.urls.apiURL, chain.urls.browserURL);
  const [sourceName] = fqn.split(":");
  const input = compactInput(await hre.run("verify:etherscan-get-minimal-input", { sourceName }));
  const encodedArgs = (await hre.ethers.getContractFactory(fqn)).interface.encodeDeploy(args).slice(2);
  const { solcLongVersion } = await hre.artifacts.getBuildInfo(fqn);
  const submitted = await explorer.verify(address, JSON.stringify(input), fqn, `v${solcLongVersion}`, encodedArgs);
  const status = await explorer.getVerificationStatus(submitted.message);
  if (!status.isSuccess()) throw new Error(status.message);
  return explorer.getContractUrl(address);
}

async function main() {
  const { chainId } = await hre.ethers.provider.getNetwork();
  const file = path.join(__dirname, "..", "..", "deployments", `${chainId}.json`);
  if (!fs.existsSync(file)) throw new Error(`no deployment for chain ${chainId}: ${file}`);
  const deployment = JSON.parse(fs.readFileSync(file, "utf8"));
  const args = constructorArgs(deployment);

  const sources = Object.entries({ ...SOURCES, ...VENUE_SOURCES }).filter(([name]) => deployment.contracts[name]);
  console.log(`Network ${hre.network.name} (chain ${chainId}): verifying ${sources.length} contracts`);
  const failed = [];
  for (const [name, contract] of sources) {
    const address = deployment.contracts[name];
    try {
      await hre.run("verify:verify", { address, contract, constructorArguments: args[name] });
      console.log(`  ${name.padEnd(20)} verified`);
    } catch (error) {
      if (/already verified/i.test(error.message)) {
        console.log(`  ${name.padEnd(20)} already verified`);
      } else if (TOO_LARGE.test(error.message)) {
        try {
          const url = await verifyCompact(address, contract, args[name]);
          console.log(`  ${name.padEnd(20)} verified with compacted library sources (partial match): ${url}`);
        } catch (retry) {
          console.log(`  ${name.padEnd(20)} FAILED after compact retry: ${retry.message.split("\n")[0]}`);
          failed.push(name);
        }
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
