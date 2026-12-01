// Moves FxDesk's trading venue to HSKSwap (a Uniswap V3 fork): creates a tKRW/tUSD pool,
// seeds one liquidity position, deploys a UniV3Adapter for that pool and points FxDesk at it.
// Updates deployments/<chainId>.json; the agent then reads prices from the HSKSwap pool.
//
//   npm run hskswap:local     (after deploy:local; deploys a local Uniswap V3 stack first)
//   npm run hskswap:testnet   (HSKSwap on HSK Chain testnet, chain id 133)
//   npm run hskswap:mainnet   (HSKSwap on HSK Chain mainnet, chain id 177)
//
// Environment (see ../.env.example):
//   HSKSWAP_ROUTER   SwapRouter02 address (default: HSKSwap's, for chain 133 and 177)
//   HSKSWAP_QUOTER   QuoterV2 address (default: HSKSwap's, for chain 133 and 177)
//   HSKSWAP_FEE      pool fee tier in hundredths of a bip (default 500 = 0.05%)
//   POOL_RATE        KRW per USD the new pool starts at (default: the deployment's initialRate)
//   POOL_USD         tUSD put into the position, plus the same value in tKRW (default 100000)
//   POOL_RANGE_BPS   price range of the position around the start price (default 2000 = ±20%)
//
// Running it again reuses the pool, the position and the adapter that are already recorded.

const fs = require("fs");
const path = require("path");
const { ethers, network } = require("hardhat");
const { usd, krw } = require("./params");

// HSKSwap periphery. Checked on-chain by this script before use: the router and the quoter
// must report the same factory, and the factory must know the fee tier.
const HSKSWAP = {
  133: { router: "0xa6914E66690c6794244B5f66a09eAEbf66254237", quoter: "0x73820d9eE5Bf1BfcD429580320FC7A374E8fa1cC" },
  177: { router: "0x2c16f75b95Cf1390c328aB70e2CEE7f4b80bD8F3", quoter: "0x603f70466fDdbE3F238220B9a74FFF419a2BbFDD" },
};

const ABI = {
  router: ["function factory() view returns (address)", "function positionManager() view returns (address)"],
  quoter: ["function factory() view returns (address)"],
  factory: [
    "function getPool(address,address,uint24) view returns (address)",
    "function feeAmountTickSpacing(uint24) view returns (int24)",
  ],
  npm: [
    "function createAndInitializePoolIfNecessary(address token0, address token1, uint24 fee, uint160 sqrtPriceX96) payable returns (address pool)",
    "function mint((address token0, address token1, uint24 fee, int24 tickLower, int24 tickUpper, uint256 amount0Desired, uint256 amount1Desired, uint256 amount0Min, uint256 amount1Min, address recipient, uint256 deadline) params) payable returns (uint256 tokenId, uint128 liquidity, uint256 amount0, uint256 amount1)",
    "event IncreaseLiquidity(uint256 indexed tokenId, uint128 liquidity, uint256 amount0, uint256 amount1)",
  ],
  pool: [
    "function slot0() view returns (uint160 sqrtPriceX96, int24 tick, uint16, uint16, uint16, uint8, bool)",
    "function liquidity() view returns (uint128)",
  ],
};

const Q96 = 2n ** 96n;
const MAX_TICK = 887272;

function isqrt(n) {
  if (n < 0n) throw new Error("isqrt of a negative number");
  if (n < 2n) return n;
  let x = 1n << BigInt(Math.ceil(n.toString(2).length / 2));
  for (;;) {
    const y = (x + n / x) >> 1n;
    if (y >= x) return x;
    x = y;
  }
}

// "1330.89" -> [133089n, 100n]
function rational(text) {
  const [whole, frac = ""] = String(text).trim().split(".");
  if (!/^\d+$/.test(whole) || !/^\d*$/.test(frac)) throw new Error(`not a positive decimal: ${text}`);
  const den = 10n ** BigInt(frac.length);
  return [BigInt(whole + frac), den];
}

// Pool price of a KRW-per-USD rate, as token1-per-token0 in raw units, sqrt'ed into Q64.96.
function poolPrice(rateText, krwIsToken0, usdDecimals, krwDecimals) {
  const [num, den] = rational(rateText);
  const usdUnit = 10n ** BigInt(usdDecimals);
  const krwUnit = 10n ** BigInt(krwDecimals);
  // token1/token0 = USD/KRW (raw) when KRW is token0, KRW/USD (raw) otherwise.
  const [pNum, pDen] = krwIsToken0 ? [usdUnit * den, num * krwUnit] : [num * krwUnit, den * usdUnit];
  return { sqrtPriceX96: isqrt((pNum << 192n) / pDen), price: Number(pNum) / Number(pDen) };
}

function tickRange(price, rangeBps, spacing) {
  const tickOf = (p) => Math.log(p) / Math.log(1.0001);
  const lower = Math.floor(tickOf(price * (1 - rangeBps / 10_000)) / spacing) * spacing;
  const upper = Math.ceil(tickOf(price * (1 + rangeBps / 10_000)) / spacing) * spacing;
  const limit = Math.floor(MAX_TICK / spacing) * spacing;
  return [Math.max(lower, -limit), Math.min(upper, limit)];
}

// A Uniswap V3 factory, position manager, SwapRouter02 and QuoterV2 for local runs, deployed
// from the official npm artifacts (dev dependency only).
async function deployLocalUniswap(signer) {
  const art = (p) => require(p);
  const make = async (artifact, args) => {
    const c = await new ethers.ContractFactory(artifact.abi, artifact.bytecode, signer).deploy(...args);
    await c.waitForDeployment();
    return c.target;
  };
  const weth = signer.address; // never used: the desk only swaps ERC-20s
  const factory = await make(art("@uniswap/v3-core/artifacts/contracts/UniswapV3Factory.sol/UniswapV3Factory.json"), []);
  const npm = await make(
    art("@uniswap/v3-periphery/artifacts/contracts/NonfungiblePositionManager.sol/NonfungiblePositionManager.json"),
    [factory, weth, ethers.ZeroAddress],
  );
  const router = await make(
    art("@uniswap/swap-router-contracts/artifacts/contracts/SwapRouter02.sol/SwapRouter02.json"),
    [ethers.ZeroAddress, factory, npm, weth],
  );
  const quoter = await make(art("@uniswap/v3-periphery/artifacts/contracts/lens/QuoterV2.sol/QuoterV2.json"), [factory, weth]);
  return { router, quoter };
}

async function setupHskswapVenue({ deployment, env: source = process.env, log = console.log }) {
  const env = (name, fallback) => (source[name] && String(source[name]).trim()) || fallback;
  const [deployer] = await ethers.getSigners();
  if (!deployer) throw new Error("No deployer account: set DEPLOYER_PRIVATE_KEY in .env");
  const { chainId } = await ethers.provider.getNetwork();
  if (Number(chainId) !== deployment.chainId) {
    throw new Error(`connected to chain ${chainId} but the deployment is for chain ${deployment.chainId}`);
  }
  const c = deployment.contracts;
  const desk = await ethers.getContractAt("FxDesk", c.FxDesk);
  if ((await desk.owner()) !== deployer.address) throw new Error(`FxDesk owner is not ${deployer.address}`);

  // Explicit settings first, then what an earlier run recorded, then HSKSwap's known addresses.
  const known = deployment.hskswap || HSKSWAP[Number(chainId)] || {};
  let routerAddr = env("HSKSWAP_ROUTER", known.router);
  let quoterAddr = env("HSKSWAP_QUOTER", known.quoter);
  if (!routerAddr && Number(chainId) === 31337) ({ router: routerAddr, quoter: quoterAddr } = await deployLocalUniswap(deployer));
  if (!routerAddr || !quoterAddr) throw new Error(`no HSKSwap router/quoter known for chain ${chainId}: set HSKSWAP_ROUTER and HSKSWAP_QUOTER`);

  const fee = Number(env("HSKSWAP_FEE", String(known.fee || 500)));
  const rateText = env("POOL_RATE", deployment.initialRate);
  const poolUsd = BigInt(env("POOL_USD", "100000"));
  const rangeBps = Number(env("POOL_RANGE_BPS", "2000"));
  if (!(rangeBps > 0 && rangeBps < 10_000)) throw new Error("POOL_RANGE_BPS must be between 0 and 10000");

  const router = new ethers.Contract(routerAddr, ABI.router, deployer);
  const quoter = new ethers.Contract(quoterAddr, ABI.quoter, deployer);
  const factoryAddr = await router.factory();
  if ((await quoter.factory()) !== factoryAddr) throw new Error("router and quoter point at different factories");
  const npmAddr = await router.positionManager();
  const factory = new ethers.Contract(factoryAddr, ABI.factory, deployer);
  const spacing = Number(await factory.feeAmountTickSpacing(fee));
  if (spacing === 0) throw new Error(`fee tier ${fee} is not enabled on factory ${factoryAddr}`);
  const npm = new ethers.Contract(npmAddr, ABI.npm, deployer);
  log(`Network ${network.name} (chain ${chainId}): HSKSwap router ${routerAddr}, factory ${factoryAddr}, fee ${fee}`);

  const tUSD = await ethers.getContractAt("TestToken", c.tUSD);
  const tKRW = await ethers.getContractAt("TestToken", c.tKRW);
  const [usdDecimals, krwDecimals] = [Number(await tUSD.decimals()), Number(await tKRW.decimals())];
  const krwIsToken0 = BigInt(c.tKRW) < BigInt(c.tUSD);
  const [token0, token1] = krwIsToken0 ? [c.tKRW, c.tUSD] : [c.tUSD, c.tKRW];
  const send = async (txPromise) => (await txPromise).wait();
  const startBalance = await ethers.provider.getBalance(deployer.address);

  // 1. Pool, created and initialized at POOL_RATE if it does not exist yet.
  const { sqrtPriceX96 } = poolPrice(rateText, krwIsToken0, usdDecimals, krwDecimals);
  let poolAddr = await factory.getPool(token0, token1, fee);
  if (poolAddr === ethers.ZeroAddress) {
    await send(npm.createAndInitializePoolIfNecessary(token0, token1, fee, sqrtPriceX96));
    poolAddr = await factory.getPool(token0, token1, fee);
    log(`  pool created at ${rateText} KRW/USD: ${poolAddr}`);
  } else {
    log(`  pool exists: ${poolAddr}`);
  }
  const pool = new ethers.Contract(poolAddr, ABI.pool, deployer);
  // The position is centred on the pool's actual price, which differs from POOL_RATE if the pool
  // already existed.
  const sqrtNow = Number((await pool.slot0()).sqrtPriceX96) / Number(Q96);
  const price = sqrtNow * sqrtNow;

  // 2. One liquidity position around the start price, unless one is already recorded.
  const recorded = deployment.hskswap && deployment.hskswap.pool === poolAddr ? deployment.hskswap : null;
  let position = recorded && recorded.positionId ? recorded : null;
  if (!position) {
    const [tickLower, tickUpper] = tickRange(price, rangeBps, spacing);
    const [num, den] = rational(rateText);
    const usdAmount = usd(poolUsd);
    const krwAmount = krw((poolUsd * num) / den);
    await send(tUSD.mint(deployer.address, usdAmount));
    await send(tKRW.mint(deployer.address, krwAmount));
    await send(tUSD.approve(npmAddr, usdAmount));
    await send(tKRW.approve(npmAddr, krwAmount));
    const [amount0, amount1] = krwIsToken0 ? [krwAmount, usdAmount] : [usdAmount, krwAmount];
    // Deadline from chain time, not the local clock: the two can differ (and do on test chains).
    const { timestamp } = await ethers.provider.getBlock("latest");
    const receipt = await send(
      npm.mint({
        token0, token1, fee, tickLower, tickUpper,
        amount0Desired: amount0, amount1Desired: amount1, amount0Min: 0, amount1Min: 0,
        recipient: deployer.address, deadline: timestamp + 1800,
      }),
    );
    const event = receipt.logs.map((l) => { try { return npm.interface.parseLog(l); } catch { return null; } })
      .find((e) => e && e.name === "IncreaseLiquidity");
    position = { positionId: event.args.tokenId.toString(), tickLower, tickUpper, liquidity: event.args.liquidity.toString() };
    log(`  liquidity position #${position.positionId}: ticks [${tickLower}, ${tickUpper}], ${poolUsd} tUSD + matching tKRW`);
  } else {
    log(`  liquidity position #${position.positionId} already recorded`);
  }

  // 3. Adapter for this router and fee tier, and FxDesk pointed at it.
  let adapterAddr = c.UniV3Adapter;
  if (adapterAddr) {
    const existing = await ethers.getContractAt("UniV3Adapter", adapterAddr);
    if ((await existing.router()) !== routerAddr || Number(await existing.fee()) !== fee) adapterAddr = undefined;
  }
  if (!adapterAddr) {
    const adapter = await (await ethers.getContractFactory("UniV3Adapter")).deploy(routerAddr, fee);
    await adapter.waitForDeployment();
    adapterAddr = adapter.target;
    log(`  UniV3Adapter ${adapterAddr}`);
  }
  if ((await desk.adapter()) !== adapterAddr) {
    await send(desk.setAdapter(adapterAddr));
    log("  FxDesk now trades through HSKSwap");
  }

  const slot = await pool.slot0();
  const spent = startBalance - (await ethers.provider.getBalance(deployer.address));
  return {
    ...deployment,
    venue: "hskswap",
    contracts: { ...c, HSKSwapPool: poolAddr, UniV3Adapter: adapterAddr },
    hskswap: {
      router: routerAddr,
      quoter: quoterAddr,
      factory: factoryAddr,
      positionManager: npmAddr,
      pool: poolAddr,
      fee,
      startRate: recorded ? recorded.startRate : rateText,
      ...position,
      tick: Number(slot.tick),
      setupAt: recorded ? recorded.setupAt : new Date().toISOString(),
      gasSpentNative: ethers.formatEther(spent), // this run only
    },
  };
}

async function main() {
  const { chainId } = await ethers.provider.getNetwork();
  const file = path.join(__dirname, "..", "..", "deployments", `${chainId}.json`);
  if (!fs.existsSync(file)) throw new Error(`no deployment for chain ${chainId}: run the deploy script first (${file})`);
  const out = await setupHskswapVenue({ deployment: JSON.parse(fs.readFileSync(file, "utf8")) });
  fs.writeFileSync(file, JSON.stringify(out, null, 2) + "\n");
  console.log(`Venue: HSKSwap pool ${out.hskswap.pool}. Gas spent: ${out.hskswap.gasSpentNative}. Written to ${path.relative(process.cwd(), file)}`);
}

if (require.main === module) {
  main().catch((error) => {
    console.error(error);
    process.exitCode = 1;
  });
}

module.exports = { setupHskswapVenue, deployLocalUniswap, poolPrice, tickRange, isqrt, rational, HSKSWAP };
