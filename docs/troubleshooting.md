# When something goes wrong

**Running the quickstart:**

- **`ImportError: cannot import name 'x402ClientSync'`:** a file named `x402.py` or `httpx.py` in your folder is being imported instead of the library. Rename it.
- **`SSL: CERTIFICATE_VERIFY_FAILED` on macOS:** python.org's Python ships without root certificates. Run its "Install Certificates.command", or use uv's own Python (`uv python install`).

**A payment:**

- **Turn on Provo's log.** `logging.basicConfig(level=logging.INFO)` shows it. What each logger writes:
  - `linkhash.provo`, at INFO: one line per receipt, with its id, rail, status, error code and message, amount and idempotency key.
  - `linkhash.provo`, as warnings: what Provo couldn't do, such as a hook that failed or a key file others can read.
  - `linkhash.provo`, at DEBUG: what each rail said that the receipt doesn't sign, such as a facilitator's message or a seller's problem detail.
  - `linkhash.core`, the core library's logger, which holds the client of LinkHash's hosted services, the policy engine and the vault, which are in early access ([join the waitlist](https://www.linkhash.ai/#join)): at INFO, an instance's key made, its enrollment at a policy engine, and each replacement of its key. At DEBUG, each request a policy engine or a vault didn't answer, and why. It never logs a key, a token or a query string.
  - `linkhash.provo`, for the policy engine and the vault: at INFO, who decides once `policy(url=…)` is made. As warnings, a payment made while the vault couldn't be reached, and a receipt the vault won't countersign, with why.

  `logging.getLogger("linkhash")` covers both loggers. With no logging configured, Python still prints their warnings to stderr, and nothing below a warning. The quickstart's payment, at INFO:

  ```text
  INFO:linkhash.provo:receipt rcpt_01a1d78273ca7462902ef0fcc024a4a0 · x402 · settled · 0.01 USDC · quickstart-3
  ```
- **Read the receipt first.** `p.receipt.error` says why in POV's terms: its `code`, `retryAction` (what to do next: `fix_configuration`, `retry_same_key`, `reconcile_first`, …) and `message`. A refusal before signing raises, and its message says the numbers (`0.01 USDC is over max_per_tx 0.005 USDC`).
- **A lost reply** (`settlement_unknown`) may have paid: never pay again; `rails.resolve(receipt, prev_hash=…)` asks the rail ([Open receipts: closing them](your-chain.md#open-receipts-closing-them)).
- **Check the chain:** `provo verify receipts.jsonl --receipt-signer-key agent.pub` names the first receipt that's wrong and why, by its line.
- **`verify` fails after you replaced the receipt key** (`… isn't a key of the identity this chain is of`): the keys were given apart, as two agents'. Give them together, oldest first: `verify(receipts, [[old, new]])`, `--receipt-signer-key OLD.pub,NEW.pub` ([A rotated key](your-chain.md#many-instances-and-a-rotated-key)).
- **`verify` fails with `an outcome POV doesn't allow: <code>'s retryAction is <action> (POV §7), not …`**, or `<code> is retryable: …`. A failed or refused receipt gives a different next step than POV's table gives its code ([`pov-registry.json`](../specs/pov-registry.json)).
  - The library always writes the table's. So a receipt that says otherwise was written by something else, or edited and signed again. Write each code's `retryAction` and `retryable` as the table gives them.
- **`verify` fails with `a decision token used for two payments: its jti … is on idempotencyKey … and …`**, or `its decisionId`. One decision's token is on the receipts of two payments. A token allows one payment. A resolution or a retry of that payment keeps its idempotency key, so it may carry the token again. Any other payment needs a decision of its own.
  - Look at the receipt it names. It is either a payment made again under a new key with an old receipt's verdict, or two chains that copied one decision.
- **`verify` fails with `a decision by policy '…' says a policy service made it, but carries no decision token`.** You gave the policy services' keys (`policy_service_keys=`, or `--policy-service-key`), and a decision in `enforce` or `shadow` mode has no token. Only the agent says the service decided it.
  - If that policy's service doesn't sign its decisions, name it with `verify(…, unsigned_policies=["…"])` or `--unsigned-policy …`. Its decisions are then counted as unsigned (`Report.unsigned`), never taken as the service's.
- **`verify` fails with `malformed receipt: a payment handed to its rail (stage settle) says when (timestamps.railSubmittedAt)`**, or `… is an RFC 3339 time with its offset`. Something other than the library wrote the receipt, since the library writes both. A time needs its offset (`Z`). A payment that reached the rail needs the time it was sent, because its decision token's expiry is checked against it.
- **`verify` fails with `the payment was submitted after its decision token expired (more than 10 s after)`:** the payment went out more than 10 seconds past its token's `exp` (60 seconds after the decision). Clocks that differ by more than that, or a payment held back after its decision: decide again just before paying.
- **`pay(q)` raises `PriceExceeded`** (its receipt `failed`, `price_exceeded`, `raise_ceiling_or_abort`): the merchant asks more now than the quote said, the payment's own ceiling. Nothing was signed. Quote again, and decide on the new price.
- **`pay()` raises `TypeError` for `prev_hash`:** every receipt is linked, so `pay()` takes `prev_hash` (your newest receipt's hash; `None` starts a chain) or `store=`.

**A policy engine (`policy(url=…)`):**

- **A `ValueError` about a setting of the policy engine's.** `policy(url=…)` takes `enrollment_token`, `instance_key` and `instrument`, in code or in the config's `policy` section, and the error names the one it can't read or doesn't take. The config's section is used only when its `url` is the address you gave ([A policy engine decides](limits.md#a-policy-engine-decides-policyurl)).
- **An `IntegrationError`.** The engine turned this agent away as it is set up, and `e.code` says why ([the engine's codes](../specs/linkhash-service-protocol.md#133-the-engines-codes)). A first run with no enrollment token, or one already used up, is one such case: ask the engine's people for a new token.
- **A payment raised `PolicyUnavailable`, and its receipt is `failed` with `policy_unavailable`.** The engine couldn't be reached, or couldn't answer. Nothing was decided or sent. Pay again under the same idempotency key once the engine is back.
- **A receipt is `policy_blocked` with `engine_error: IntegrationError`.** The setup is wrong, for example an instrument your group may not use, or a key that was revoked. The log has the engine's own words.
- **A receipt is `policy_blocked` with `engine_error: PolicyServiceError`.** A verdict didn't check against the engine's published key.
- **Two processes share one instance key file.** Each request's number is higher than the last; processes sharing a key must share one count. Give each running copy a file of its own.

## Pitfalls

Each is how a protocol, an SDK, a node or a tool behaves. Provo handles the ones it can; the rest are for your code.

Each rail's main rules are on its own page, in its "What to know" list. They are on the pages for [x402](rails/x402.md#what-to-know), [MPP](rails/mpp.md#push-mode-what-to-know), [ACP](rails/acp.md#what-to-know), [UCP](rails/ucp.md#what-to-know), [Stripe's shared payment tokens](rails/acp.md#paying-a-checkout-through-stripe-acp-and-ucp), [Stripe Issuing](rails/cards.md#stripe-issuing-what-to-know) and [Lithic](rails/cards.md#lithic-what-to-know).

These are the rest, and the ones that cross rails.

**x402 SDK**
- **Spend controls run before any hook.** A payment they refuse fires no SDK hook, not even `on_payment_creation_failure`. Provo records it from its HTTP client subclass instead.
- **The response hook doesn't fire on x402 v1 or on lost replies.** Provo reads those at the HTTP layer, which is why you pay through what `attach` returns.
- **A hook that raises turns a settled payment into an error,** and a retry would pay twice. Provo's hooks never raise.
- **Permit2 is v2-only**, and its signer needs an RPC (`EthAccountSignerWithRPC`) for the gasless approval.
- **A seller may omit `resource`** (it's optional in x402 v2). The receipt then names the URL you requested.
- **`success: false` with `settlement_pending`** means broadcast but unconfirmed, not `failed`: with the transaction named, `pending` · `network` (`conditional`, the transaction its `railReference`), and `resolve()` reads the chain; naming none, `settlement_unknown`.
- **After a version-2 payment, the SDK's client fails on a 402 that asks again with a version-1 payload in its `PAYMENT-REQUIRED` header** (x402 2.28.0, the SDK's behavior: its `PaymentRequiredV1` has no `extensions`). The request raises before Provo can read the seller's answer. A version-1 payment asked again that way is read as usual: its price is `maxAmountRequired`.
- **A facilitator may write words after a reason's name** (x402.org: `invalid_exact_evm_transaction_failed: Missing or invalid parameters…`, its node refusing its settlement transaction). Provo reads the name, and the words only to tell a refused send from one that timed out. That name isn't among the SDK's reasons, so the SDK checker records it as seen live.
- **Timeouts:** a paid request waits while the seller settles on-chain, often for several seconds.
  - `requests` has no default timeout, so `pay()` and `quote()` give a `requests` client you attached 60 seconds when you set none. In a `payment()` block of your own, pass `timeout=` yourself. If you set one, allow 60 seconds or more: `provo.http(url, timeout=60)`.
  - An httpx client keeps its own timeout, 5 seconds by default. Raise it for paid requests.
  - A timeout after the payment was sent is `settlement_unknown`.

**Public RPC nodes**
- **Python's `urllib` default `User-Agent` is refused** (HTTP 403) by Base Sepolia's public node and by toncenter. Send a real one: `urllib.request.Request(url, headers={"User-Agent": "my-agent/1.0"})`.
- **`eth_getLogs` ranges are capped** (Base Sepolia's public node: 100 blocks, HTTP 413). Search back in windows: Provo does, `log_window_blocks` at a time (`X402Config(log_window_blocks=100)`).
- **toncenter without an API key** rate-limits (HTTP 429). Get a key from @toncenter on Telegram, and pass it: `X402Config(toncenter_api_key=…)`, `check_on_chain(…, toncenter_api_key=…)`.
- **One RPC URL, several nodes out of sync.** A public RPC (Mezo testnet's, for one) can answer the same request with the answer, then `null`, then the answer again, seconds apart. `eth_getTransactionReceipt` can miss a transaction settled moments ago for minutes, and `eth_getTransactionByHash` can show one mined long before in one call and not in the next. A single "not found" isn't proof:
  - `check_on_chain` asks again before it reports a transaction missing.
  - `resolve()` reads each same-amount transfer's transaction to find a lost Permit2 payment's nonce. It looks past one the node won't give, and says it can't tell yet only when none it read carries the nonce: check again later.

**TON**
- **The public x402 facilitator doesn't settle TON.** For tests, run the SDK's `x402FacilitatorSync` with its TON scheme in-process; it needs a highload v3 wallet holding at least 1.04 TON, and each settlement costs it about 0.0125 TON.
- **The SDK's default testnet USDT can only be minted by its owner.** Deploy a test token from TON's official [`jetton-contract`](https://github.com/ton-blockchain/jetton-contract).
- **Fund a never-used wallet at its non-bounceable address** (`0Q…` on testnet); coins sent to the bounceable form bounce back.
- **A lost TON reply can't be found by message hash,** because the facilitator builds the message. Provo looks for the payer wallet's transaction carrying the payer's signed body, which is relayed unchanged.

**Mezo**
- **The public x402 facilitator doesn't settle Mezo.** For tests, run the SDK's `x402FacilitatorSync` with `register_exact_evm_facilitator` and a `FacilitatorWeb3Signer` holding test BTC for gas.
- **Mezo's mUSD has 18 decimals and pays through Permit2.** Its gasless approval needs the seller to declare the EIP-2612 extension, and an RPC on the payer's signer.
- **Minting test mUSD needs a 2,000 mUSD loan,** more than a faucet gives. Deploy an 18-decimal permit token instead (`packages/linkhash-provo/scripts/mezo-testnet/`, [Mezo testnet](testnets.md#mezo-testnet)).

**x402 `upto`** and **Permit2's approval:** on [x402's page](rails/x402.md#what-to-know).

**EVM logs**
- **EIP-3009's `AuthorizationUsed` event has empty data** (`0x`): both its fields are indexed. Code that reads a log's data as a number must treat `0x` as zero.

**Solana**
- **The transaction ID is the facilitator's signature,** added when it settles, so it isn't known before. The payer's own signature is in the same transaction: Provo records it, and finds the transaction by it among the payer's transactions (`getSignaturesForAddress`, then `getTransaction`).
- **A transaction lands within about 150 blocks (about a minute) of its blockhash, or never.** Once `isBlockhashValid` says no and the transaction isn't on chain, nothing moved. Ask about the blockhash first, then search: whatever the search finds after that is all there will ever be.

**Lithic:** on [the cards page](rails/cards.md#lithic-what-to-know).

**`provo-sdk-check`** ([Checking a newer SDK](reference.md#checking-a-newer-sdk)):

- **It reports web3 8 against 7.16.0.** Nothing pins web3. With pympp installed it resolves to web3 7.16.0, the version the checker compares with. x402 alone installs web3 8, and the checker still checks everything Provo reads from it.
- **`--live` refuses your Lithic `base_url`.** It accepts only Lithic's sandbox over https, this machine (`localhost`, `127.0.0.1` or `::1`), or a `.localhost` or `.test` name. Lithic tells sandbox from production by the address alone.

**Development machine:** a script named `x402.py` or `httpx.py`, and python.org's macOS Python without root certificates: see the top of this page.
