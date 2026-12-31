# Setting up testnets and keys

**Testnet keys only.** Never fund these wallets with real assets, and never commit the wallet file to a public repo.

## What the live tests read

Each key comes from a file you keep outside the repository (`chmod 600`), named by a variable:

| Variable | Set it to | Read by |
|---|---|---|
| `PROVO_LIVE_TESTNET` | `1` | every live test: without it, they skip |
| `PROVO_TESTNET_WALLETS` | the wallet file ([below](#create-a-wallet-file)) | the x402 and MPP live tests |
| `PROVO_TONCENTER_KEY_FILE` | a file holding your toncenter testnet key ([TON testnet](#ton-testnet)) | `test_x402_ton.py` |
| `PROVO_STRIPE_TEST_KEY_FILE` | a file holding a Stripe test key ([Cards](rails/cards.md)). It is the agent's sandbox, which issues the shared payment tokens, so it needs a Stripe profile of its own. For CI, `test_card_stripe.py` alone also takes the key itself, in `PROVO_STRIPE_TEST_KEY`, which wins | `test_card_stripe.py`, `test_stripe_tokens.py`, `test_ucp_checkout.py`, `test_acp_checkout.py` |
| `PROVO_STRIPE_SELLER_KEY_FILE` | a file holding the test key of a second sandbox, the seller's, which charges the tokens. Stripe won't let an account issue a token to its own profile | `test_stripe_tokens.py`, `test_ucp_checkout.py`, `test_acp_checkout.py` |
| `PROVO_STRIPE_SELLER_PROFILE` | that second sandbox's Stripe profile, `profile_…` (its Dashboard, Profiles) | the same |
| `PROVO_LITHIC_SANDBOX_KEY_FILE` | a file holding a Lithic sandbox key ([Cards](rails/cards.md)) | `test_card_lithic.py` |

**The card tests reuse what the account already has.**

- `PROVO_STRIPE_CARDHOLDER` and `PROVO_STRIPE_CARD` name a Stripe cardholder and card. `PROVO_LITHIC_CARD` names a Lithic card.
- The tests make a cardholder or card only with `PROVO_STRIPE_CREATE=1` or `PROVO_LITHIC_CREATE=1`, when the account has none.
- With no cardholder or card to use, and no permission to make one, the tests that need it skip. Each issuing test uses a card of its own, which it closes.
- Lithic's sandbox has no cap on the number of cards. Stripe's Issuing program caps the cards an account makes in a week ([Stripe Issuing: what to know](rails/cards.md#stripe-issuing-what-to-know)). So Stripe's issuing test makes at most one card a run. It skips, and makes none, while the account is within a few cards of that cap, counted from Stripe's own list, which leaves the rest for you.

The Stripe test finds its cardholder and card by those variables. Otherwise it uses a cardholder saved beside the key file, or else any active one in the account, and one of its cards. It never cancels that card. Its approved charges are a dollar or less, so the program's daily limit per card covers every run.

The Lithic test reuses an open card with memo `provo-test`. Besides the card it issues, it makes two cards and an auth rule of its own for its merchant-lock check, and closes and deletes them afterward.

**The setup scripts install exact packages.** The TON and Mezo scripts read the wallet keys. So every npm package they use, dependencies included, is pinned by a committed `package-lock.json`, with a checksum for each.

Install with `npm ci --ignore-scripts`, which installs exactly the lock file and fails if `package.json` disagrees. Never use `npm install`, which can resolve newer versions. A test keeps each lock file in step with its `package.json`.

## Create a wallet file

The wallet file holds new random keys for every network:

- a payer and a seller each on Base Sepolia, Solana devnet and TON testnet (the EVM pair also pays on Mezo testnet);
- a TON facilitator wallet and a Mezo facilitator wallet.

```bash
cd packages/linkhash-provo
uv run --group x402 python scripts/new_testnet_wallets.py ~/provo-testnet-wallets.json
export PROVO_TESTNET_WALLETS=~/provo-testnet-wallets.json
```

The script never overwrites a file and writes it `0600`. It prints the addresses to fund.

## Base Sepolia (EVM: EIP-3009 and Permit2)

- Get test USDC for `evm_payer` at https://faucet.circle.com. Choose Base Sepolia, and paste the address. One request covers many runs.
- That's all. The payer needs no ETH, because the public facilitator (`x402.org/facilitator`) pays the gas. Permit2's one-time approval is gasless too (EIP-2612).
- The tests use the public RPC `https://sepolia.base.org`.

The public facilitator's wallet can itself run out of test ETH. Its payments on Base Sepolia then fail until it is refilled. Two ways around it:

**Another public facilitator.** `export PROVO_X402_FACILITATOR=https://facilitator.payai.network`. It pays the gas, for Solana too. It doesn't settle `upto` there, so that test is skipped. The Mezo tests pay one.

**Your own.** Run the SDK's facilitator inside the tests, with a wallet of yours:

1. Make a file, `0600`, with a new test key: `{"base_facilitator": {"address": "0x…", "key": "0x…"}}`.
2. Get test ETH for that address from one of [Base's faucets](https://docs.base.org/chain/network-faucets). It pays only the gas.
3. `export PROVO_BASE_FACILITATOR=` the file's path. Solana still goes through the public facilitator.

## Solana devnet

- Get test USDC for `sol_payer` at https://faucet.circle.com. Choose Solana devnet.
- No SOL is needed. The facilitator is the fee payer.
- The tests use `https://api.devnet.solana.com`.

## TON testnet

TON takes more steps. The public facilitator doesn't settle TON, so the tests run the SDK's own facilitator in-process, with a test token you deploy.

1. **A toncenter API key.** Message @toncenter on Telegram, and ask for a testnet key. Without the file, the TON tests skip and the setup script stops. Save the key to it:

   ```bash
   printf '%s' 'YOUR-TESTNET-KEY' > ~/provo-toncenter-key && chmod 600 ~/provo-toncenter-key
   export PROVO_TONCENTER_KEY_FILE=~/provo-toncenter-key
   ```

2. **Test TON.** Get it from the official faucet bot **@testgiver_ton_bot** on Telegram. It limits how much you get and how often. Beware of lookalikes such as `test_giver_ton_bot`. Send it to the non-bounceable `0Q…` addresses the script printed. Coins sent to a new wallet's bounceable form bounce back. You need:
   - about **2 TON** for a deployer wallet (next step), which deploys the token and funds the facilitator;
   - a little for `ton_payer`, so its wallet gets deployed.
3. **A deployer wallet.** Create a testnet wallet in a TON wallet app (W5 / v5r1), and fund it. Add its 24-word recovery phrase and raw address to the wallet file:

   ```json
   "ton_deployer": {"mnemonic": "word1 word2 … word24", "address": "0:…"}
   ```

   If the address is wrong, the setup script stops and prints the right one.
4. **Deploy the test token, mint it, and fund the facilitator.** Only its owner can mint the SDK's default testnet USDT, so you deploy your own token from TON's official contract. `setup.js` checks the chain before each step, so re-running it is safe.

   ```bash
   git clone https://github.com/ton-blockchain/jetton-contract /tmp/jetton && git -C /tmp/jetton checkout d55f228
   ```

   ```bash
   cd scripts/ton-testnet && npm ci --ignore-scripts && cd ../..   # from packages/linkhash-provo, as every command below
   ```

   ```bash
   node scripts/ton-testnet/setup.js /tmp/jetton "$PROVO_TESTNET_WALLETS" "$PROVO_TONCENTER_KEY_FILE"
   ```

   It does three things:
   - deploys the token (6 decimals);
   - mints 1,000 tokens to `ton_payer`;
   - sends the facilitator 1.2 TON. The facilitator refuses to settle below 1.04 TON, and each settlement costs it about 0.0125 TON.
5. **Record the token.** Copy `jettonMinter` from the script's output into `ton_test_jetton.minter` in the wallet file.

## Mezo testnet

The public facilitator doesn't settle Mezo either. So the tests run the SDK's EVM facilitator in-process, with an 18-decimal test token you deploy.

Minting Mezo's own mUSD needs a 2,000 mUSD minimum loan. So the tests use a token of the same shape: 18 decimals with EIP-2612 permits, paid through Permit2 with the gasless approval.

The payer and seller are the `evm_payer` and `evm_seller` from [the wallet file](#create-a-wallet-file). Only `mezo_facilitator` needs funding.

1. **Test BTC** (Mezo's gas token) for `mezo_facilitator`:
   1. Open the official faucet, [faucet.test.mezo.org](https://faucet.test.mezo.org).
   2. Paste `mezo_facilitator`'s address, which `new_testnet_wallets.py` printed and the wallet file holds. Don't paste the payer's. The payer needs no BTC, because Permit2's gasless approval lets the facilitator pay every fee.
   3. Solve the CAPTCHA and request.
   4. Check that it arrived. `setup.js`, in the next step, prints the balance and stops if it's 0.

   One request gives far more than the tests need. Deploying the token and each settlement cost a tiny fraction of it. Nothing else needs funding. The seller only receives, and the payer's tokens come from the deploy.
2. **Deploy the token and mint it to the payer.**

   ```bash
   cd scripts/mezo-testnet && npm ci --ignore-scripts && cd ../..
   node scripts/mezo-testnet/setup.js "$PROVO_TESTNET_WALLETS"
   ```

   The script compiles `ProvoTestToken.sol`, which is OpenZeppelin's ERC-20 with permits. It deploys the token from `mezo_facilitator`, mints 1,000,000 PTUSD to `evm_payer`, and writes the token's address to `mezo_test_token.address`. Re-running it is safe.
3. **For Mezo in PUSD, deploy a second token the same way.** PUSD is a USDC-shaped token with EIP-3009. x402's batch settlement deposits with it, and LinkHash's hosted vault can sign for it (it is in early access: [join the waitlist](https://www.linkhash.ai/#join)). The live tests don't need it:

   ```bash
   node scripts/mezo-testnet/setup-3009.js "$PROVO_TESTNET_WALLETS"
   ```

   It compiles `ProvoTestUSD3009.sol` (6 decimals, EIP-2612 and EIP-3009), deploys it from `mezo_facilitator`, mints 1,000,000 PUSD to `evm_payer`, and writes it to `mezo_usd` in the wallet file. Re-running it is safe.

## Tempo testnet (MPP)

Nothing to set up. The MPP live tests pay from the wallet file's `evm_payer`, and the charge tests top it up from Tempo's testnet faucet when it runs low. The session test doesn't, so run the charge tests first with a new wallet. A session's seller is a fresh account the faucet funds ([Testing against Tempo](rails/mpp.md#testing-against-tempo)).

## Run the live tests

Run them as [Tests](contributing.md#tests) says, and check that nothing skipped. The MPP tests, and some x402 tests, print an explorer link. The others print a transaction, a payment's or a receipt's id, or a summary.

## Keeping the wallets funded

Each paid test spends a cent or so of test USDC or of the TON test token, or a few of the 1,000,000 Mezo test tokens minted. Refill from the same faucets.

- **The Mezo test token** has no mint function. If it ever runs out, clear `mezo_test_token.address` and re-run `setup.js` to deploy a fresh one.
- **The TON facilitator** needs topping up before it nears 1.04 TON. Re-run `setup.js` with TON in the deployer, or use the bot.
