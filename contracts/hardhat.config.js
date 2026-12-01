require("dotenv").config({ path: require("path").join(__dirname, "..", ".env") });
require("@nomicfoundation/hardhat-ethers");
require("@nomicfoundation/hardhat-chai-matchers");
require("@nomicfoundation/hardhat-verify");

const { subtask } = require("hardhat/config");
const { TASK_COMPILE_SOLIDITY_GET_SOLC_BUILD } = require("hardhat/builtin-tasks/task-names");

const SOLC_VERSION = "0.8.24";

// Offline / CI mode: compile with the solc-js build shipped in node_modules
// instead of downloading a native compiler. Enable with WONWAY_LOCAL_SOLCJS=1.
if (process.env.WONWAY_LOCAL_SOLCJS === "1") {
  subtask(TASK_COMPILE_SOLIDITY_GET_SOLC_BUILD, async (args, _hre, runSuper) => {
    if (args.solcVersion !== SOLC_VERSION) return runSuper();
    const solc = require("solc");
    return {
      compilerPath: require.resolve("solc/soljson.js"),
      isSolcJs: true,
      version: SOLC_VERSION,
      longVersion: solc.version().replace(".Emscripten.clang", ""),
    };
  });
}

const accounts = process.env.DEPLOYER_PRIVATE_KEY ? [process.env.DEPLOYER_PRIVATE_KEY] : [];

/** @type {import("hardhat/config").HardhatUserConfig} */
module.exports = {
  solidity: {
    version: SOLC_VERSION,
    settings: {
      optimizer: { enabled: true, runs: 200 },
      // "paris" avoids PUSH0/MCOPY so the bytecode runs on any EVM L2.
      evmVersion: "paris",
    },
  },
  networks: {
    hardhat: { chainId: 31337 },
    localhost: { url: "http://127.0.0.1:8545", chainId: 31337 },
    hskTestnet: {
      url: process.env.HSK_TESTNET_RPC || "https://testnet.hsk.xyz",
      chainId: 133,
      accounts,
    },
    hskMainnet: {
      url: process.env.HSK_MAINNET_RPC || "https://mainnet.hsk.xyz",
      chainId: 177,
      accounts,
    },
  },
  // Source verification on the official Blockscout explorers (docs.hskchain.net, Network Info).
  // The testnet explorer runs its own API; the mainnet one is hosted by Blockscout and needs a
  // free key from dev.blockscout.com.
  etherscan: {
    apiKey: {
      hskTestnet: process.env.BLOCKSCOUT_API_KEY || "not-needed",
      hskMainnet: process.env.BLOCKSCOUT_API_KEY || "",
    },
    customChains: [
      {
        network: "hskTestnet",
        chainId: 133,
        urls: { apiURL: "https://testnet-explorer.hskchain.net/api", browserURL: "https://testnet-explorer.hskchain.net" },
      },
      {
        network: "hskMainnet",
        chainId: 177,
        urls: { apiURL: "https://api.blockscout.com/177/api", browserURL: "https://hsk.blockscout.com" },
      },
    ],
  },
  sourcify: { enabled: false },
};
