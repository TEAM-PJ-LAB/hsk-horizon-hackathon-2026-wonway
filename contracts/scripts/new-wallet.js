// Creates a fresh, project-only deployer wallet and stores its key in ../.env.
// Prints the address only. The private key is never shown and an existing key is never replaced.
//
//   npm run wallet:new

const fs = require("fs");
const path = require("path");
const { Wallet } = require("ethers");

const root = path.join(__dirname, "..", "..");
const envPath = path.join(root, ".env");
const examplePath = path.join(root, ".env.example");
const KEY = "DEPLOYER_PRIVATE_KEY";

function main() {
  if (!fs.existsSync(envPath)) fs.copyFileSync(examplePath, envPath);
  const text = fs.readFileSync(envPath, "utf8");
  const match = text.match(new RegExp(`^${KEY}=(.*)$`, "m"));

  if (match && match[1].trim()) {
    const address = new Wallet(match[1].trim()).address;
    console.log(`A deployer key already exists in .env. Address: ${address}`);
    return;
  }

  const wallet = Wallet.createRandom();
  const line = `${KEY}=${wallet.privateKey}`;
  const next = match ? text.replace(new RegExp(`^${KEY}=.*$`, "m"), line) : `${line}\n${text}`;
  fs.writeFileSync(envPath, next);
  fs.chmodSync(envPath, 0o600); // readable by the owner only
  console.log("New deployer wallet created. The private key was saved to .env (never share or commit that file).");
  console.log(`Address: ${wallet.address}`);
  console.log("Next: request testnet HSK for this address from the HSK Chain testnet faucet, then run `npm run deploy:testnet`.");
}

main();
