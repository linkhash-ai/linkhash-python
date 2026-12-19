// TON testnet setup for Provo's local x402 tests (testnet only, no real value).
// 1. deploy a test jetton (ton-blockchain/jetton-contract, compiled build/*.json) from the deployer
// 2. mint test tokens to the TON payer
// 3. fund the local facilitator's highload wallet
// Each step checks the chain first, so re-running is safe.
// Usage: node setup.js <jetton-contract-dir> <wallets.json> <toncenter-key-file>
// Needs ton_deployer.mnemonic (24 words, a v5r1 testnet wallet holding about 2 TON) in the wallet file.

const fs = require("fs");
const { TonClient, WalletContractV5R1, internal, SendMode } = require("@ton/ton");
const { Address, Cell, beginCell, contractAddress, toNano, fromNano } = require("@ton/core");
const { mnemonicToPrivateKey } = require("@ton/crypto");

const [repo, walletsFile, keyFile] = process.argv.slice(2);
if (!keyFile) {
  console.error("usage: node setup.js <jetton-contract-dir> <wallets.json> <toncenter-key-file>");
  process.exit(1);
}
const W = JSON.parse(fs.readFileSync(walletsFile, "utf8"));
const apiKey = fs.readFileSync(keyFile, "utf8").trim();
const client = new TonClient({ endpoint: "https://testnet.toncenter.com/api/v2/jsonRPC", apiKey });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const code = (name) => Cell.fromBoc(Buffer.from(JSON.parse(fs.readFileSync(`${repo}/build/${name}.compiled.json`)).hex, "hex"))[0];

const OP = { top_up: 0xd372158c, mint: 0x642b7d07, internal_transfer: 0x178d4519 };
const MINT_UNITS = 1_000_000_000n; // 1,000 tokens at 6 decimals
const METADATA_URI = "https://example.com/provo-test-jetton.json";

async function main() {
  const kp = await mnemonicToPrivateKey(W.ton_deployer.mnemonic.split(" "));
  const wallet = WalletContractV5R1.create({ workchain: 0, publicKey: kp.publicKey, walletId: { networkGlobalId: -3 } });
  if (wallet.address.toRawString() !== W.ton_deployer.address) {
    throw new Error(`deployer address mismatch: ${wallet.address.toRawString()}`);
  }
  const deployer = client.open(wallet);
  const payer = Address.parse(W.ton_payer.address);
  const facilitator = Address.parse(W.ton_facilitator.address);

  const walletCode = code("JettonWallet");
  const minterData = beginCell()
    .storeCoins(0)
    .storeAddress(wallet.address) // admin
    .storeAddress(null) // transfer admin
    .storeRef(walletCode)
    .storeRef(beginCell().storeStringRefTail(METADATA_URI).endCell())
    .endCell();
  const init = { code: code("JettonMinter"), data: minterData };
  const minter = contractAddress(0, init);
  console.log("deployer balance:", fromNano(await client.getBalance(wallet.address)), "TON");
  console.log("jetton minter:", minter.toRawString());

  async function send(label, msg) {
    const seqno = await deployer.getSeqno().catch(() => 0);
    await deployer.sendTransfer({ seqno, secretKey: kp.secretKey, sendMode: SendMode.PAY_GAS_SEPARATELY, messages: [internal(msg)] });
    for (let i = 0; i < 40; i++) {
      await sleep(3000);
      const now = await deployer.getSeqno().catch(() => 0);
      if (now > seqno) { console.log(`${label}: confirmed (seqno ${now})`); return; }
    }
    throw new Error(`${label}: not confirmed after 120 s`);
  }

  // 1. deploy the minter
  if ((await client.getContractState(minter)).state !== "active") {
    await send("deploy minter", { to: minter, value: toNano("0.1"), init, bounce: false,
      body: beginCell().storeUint(OP.top_up, 32).storeUint(0, 64).endCell() });
    for (let i = 0; i < 20 && (await client.getContractState(minter)).state !== "active"; i++) await sleep(3000);
  } else console.log("deploy minter: already active");

  // 2. mint to the payer
  const jettonWalletOf = async (owner) => (await client.runMethod(minter, "get_wallet_address",
    [{ type: "slice", cell: beginCell().storeAddress(owner).endCell() }])).stack.readAddress();
  const balanceOf = async (jw) => {
    if ((await client.getContractState(jw)).state !== "active") return 0n;
    return (await client.runMethod(jw, "get_wallet_data")).stack.readBigNumber();
  };
  const payerJw = await jettonWalletOf(payer);
  if ((await balanceOf(payerJw)) < MINT_UNITS) {
    const transfer = beginCell().storeUint(OP.internal_transfer, 32).storeUint(0, 64)
      .storeCoins(MINT_UNITS).storeAddress(null).storeAddress(wallet.address)
      .storeCoins(0).storeMaybeRef(null).endCell();
    const body = beginCell().storeUint(OP.mint, 32).storeUint(0, 64)
      .storeAddress(payer).storeCoins(toNano("0.1")).storeRef(transfer).endCell();
    await send("mint to payer", { to: minter, value: toNano("0.15"), body, bounce: true });
    for (let i = 0; i < 20 && (await balanceOf(payerJw)) < MINT_UNITS; i++) await sleep(3000);
  } else console.log("mint to payer: already done");

  // 3. fund the facilitator (the SDK needs >= 1.04 TON there)
  if ((await client.getBalance(facilitator)) < toNano("1.1")) {
    await send("fund facilitator", { to: facilitator, value: toNano("1.2"), bounce: false });
    for (let i = 0; i < 20 && (await client.getBalance(facilitator)) < toNano("1.1"); i++) await sleep(3000);
  } else console.log("fund facilitator: already done");

  console.log(JSON.stringify({
    jettonMinter: minter.toRawString(),
    payerJettonWallet: payerJw.toRawString(),
    payerJettonBalance: (await balanceOf(payerJw)).toString(),
    facilitatorTon: fromNano(await client.getBalance(facilitator)),
    deployerTon: fromNano(await client.getBalance(wallet.address)),
  }, null, 2));
}

main().catch((e) => { console.error("FAILED:", e.message); process.exit(1); });
