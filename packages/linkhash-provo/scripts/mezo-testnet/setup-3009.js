// Mezo testnet: a USDC-shaped test token with EIP-3009 (testnet only, no real value), for paying Mezo through a vault
// (which signs EIP-3009 alone) and for x402 batch settlement (whose deposit collector calls receiveWithAuthorization).
// 1. check the Mezo facilitator wallet holds test BTC (gas), from https://faucet.test.mezo.org
// 2. compile and deploy ProvoTestUSD3009 (6 decimals, EIP-2612 and EIP-3009), minting 1,000,000 to evm_payer
// 3. write it to mezo_usd in the wallet file: {address, name, version, symbol, decimals}
// Each step checks the chain first, so re-running is safe.
// Usage: node setup-3009.js <wallets.json>

const fs = require("fs");
const path = require("path");
const solc = require("solc");
const { ethers } = require("ethers");

const RPC = "https://rpc.test.mezo.org";
const CHAIN_ID = 31611n;
const EXPECT = { name: "Provo Test USD", version: "1", symbol: "PUSD", decimals: 6 };
const SUPPLY = ethers.parseUnits("1000000", EXPECT.decimals);

const walletsFile = process.argv[2];
if (!walletsFile) {
  console.error("usage: node setup-3009.js <wallets.json>");
  process.exit(1);
}
const W = JSON.parse(fs.readFileSync(walletsFile, "utf8"));

function compile() {
  const file = "ProvoTestUSD3009.sol";
  const input = {
    language: "Solidity",
    sources: { [file]: { content: fs.readFileSync(path.join(__dirname, file), "utf8") } },
    settings: { evmVersion: "paris", optimizer: { enabled: true, runs: 200 },
                outputSelection: { "*": { "*": ["abi", "evm.bytecode.object"] } } },
  };
  const findImports = (p) => {
    try { return { contents: fs.readFileSync(require.resolve(p), "utf8") }; }
    catch (e) { return { error: `not found: ${p}` }; }
  };
  const out = JSON.parse(solc.compile(JSON.stringify(input), { import: findImports }));
  const errors = (out.errors || []).filter((e) => e.severity === "error");
  if (errors.length) throw new Error(errors.map((e) => e.formattedMessage).join("\n"));
  const c = out.contracts[file].ProvoTestUSD3009;
  return { abi: c.abi, bytecode: "0x" + c.evm.bytecode.object };
}

async function main() {
  const provider = new ethers.JsonRpcProvider(RPC);
  const { chainId } = await provider.getNetwork();
  if (chainId !== CHAIN_ID) throw new Error(`expected Mezo testnet (31611), got chain ${chainId}`);
  const deployer = new ethers.Wallet("0x" + W.mezo_facilitator.key.replace(/^0x/, ""), provider);
  if (deployer.address !== W.mezo_facilitator.address) throw new Error("mezo_facilitator address mismatch");
  const payer = W.evm_payer.address;

  const btc = await provider.getBalance(deployer.address);
  console.log(`facilitator ${deployer.address}: ${ethers.formatEther(btc)} test BTC`);
  if (btc === 0n) {
    console.error("fund it first at https://faucet.test.mezo.org (testnet BTC pays the gas)");
    process.exit(1);
  }

  const { abi, bytecode } = compile();
  let address = (W.mezo_usd || {}).address;
  if (address && (await provider.getCode(address)) !== "0x") {
    console.log(`token already deployed: ${address}`);
  } else {
    const factory = new ethers.ContractFactory(abi, bytecode, deployer);
    const token = await factory.deploy(payer, SUPPLY);
    await token.waitForDeployment();
    address = await token.getAddress();
    console.log(`deployed ProvoTestUSD3009: ${address} (tx ${token.deploymentTransaction().hash})`);
    W.mezo_usd = { address, ...EXPECT,
                   note: "Testnet only. Set by scripts/mezo-testnet/setup-3009.js: EIP-3009, for a vault and batch settlement" };
    const mode = fs.statSync(walletsFile).mode & 0o777;
    fs.writeFileSync(walletsFile, JSON.stringify(W, null, 2));
    fs.chmodSync(walletsFile, mode);
    console.log(`wrote mezo_usd to ${walletsFile}`);
  }

  const token = new ethers.Contract(address, abi, provider);
  const [name, symbol, decimals, version, bal] = await Promise.all(
    [token.name(), token.symbol(), token.decimals(), token.version(), token.balanceOf(payer)]);
  if (name !== EXPECT.name || symbol !== EXPECT.symbol || Number(decimals) !== EXPECT.decimals || version !== EXPECT.version) {
    throw new Error(`token is ${name} ${symbol} ${decimals} v${version}, expected ` +
                    `${EXPECT.name} ${EXPECT.symbol} ${EXPECT.decimals} v${EXPECT.version}`);
  }
  console.log(`payer ${payer}: ${ethers.formatUnits(bal, EXPECT.decimals)} ${symbol}`);
  console.log(`explorer: https://explorer.test.mezo.org/address/${address}`);
}

main().catch((e) => { console.error(e.message || e); process.exit(1); });
