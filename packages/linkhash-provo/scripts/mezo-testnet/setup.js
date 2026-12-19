// Mezo testnet setup for Provo's local x402 tests (testnet only, no real value).
// 1. check the Mezo facilitator wallet holds test BTC (gas), from https://faucet.test.mezo.org
// 2. compile and deploy ProvoTestToken (18 decimals, EIP-2612), minting 1,000,000 to evm_payer
// 3. write its address to mezo_test_token.address in the wallet file
// Each step checks the chain first, so re-running is safe.
// Usage: node setup.js <wallets.json>

const fs = require("fs");
const path = require("path");
const solc = require("solc");
const { ethers } = require("ethers");

const RPC = "https://rpc.test.mezo.org";
const CHAIN_ID = 31611n;
const SUPPLY = ethers.parseUnits("1000000", 18);

const walletsFile = process.argv[2];
if (!walletsFile) {
  console.error("usage: node setup.js <wallets.json>");
  process.exit(1);
}
const W = JSON.parse(fs.readFileSync(walletsFile, "utf8"));

function compile() {
  const source = fs.readFileSync(path.join(__dirname, "ProvoTestToken.sol"), "utf8");
  const input = {
    language: "Solidity",
    sources: { "ProvoTestToken.sol": { content: source } },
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
  const c = out.contracts["ProvoTestToken.sol"].ProvoTestToken;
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
  let address = W.mezo_test_token.address;
  if (address && (await provider.getCode(address)) !== "0x") {
    console.log(`token already deployed: ${address}`);
  } else {
    const factory = new ethers.ContractFactory(abi, bytecode, deployer);
    const token = await factory.deploy(payer, SUPPLY);
    await token.waitForDeployment();
    address = await token.getAddress();
    console.log(`deployed ProvoTestToken: ${address} (tx ${token.deploymentTransaction().hash})`);
    W.mezo_test_token.address = address;
    const mode = fs.statSync(walletsFile).mode & 0o777;
    fs.writeFileSync(walletsFile, JSON.stringify(W, null, 2));
    fs.chmodSync(walletsFile, mode);
    console.log(`wrote mezo_test_token.address to ${walletsFile}`);
  }

  const token = new ethers.Contract(address, abi, provider);
  const [name, symbol, decimals, bal] = await Promise.all(
    [token.name(), token.symbol(), token.decimals(), token.balanceOf(payer)]);
  const expect = W.mezo_test_token;
  if (name !== expect.name || symbol !== expect.symbol || Number(decimals) !== expect.decimals) {
    throw new Error(`token is ${name} ${symbol} ${decimals}, but the wallet file says ` +
                    `${expect.name} ${expect.symbol} ${expect.decimals}`);
  }
  console.log(`payer ${payer}: ${ethers.formatUnits(bal, 18)} ${symbol}`);
  console.log(`explorer: https://explorer.test.mezo.org/address/${address}`);
}

main().catch((e) => { console.error(e.message || e); process.exit(1); });
