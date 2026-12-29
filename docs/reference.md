# Reference

## Public API

What you may import, and rely on:

- **`linkhash.core`**, and each of its modules, through its `__all__`: records, chains, signing, anchors and `verify()`.
- **`linkhash.provo`**: every name in its `__all__`. `linkhash.provo.rails.<rail>` (`x402`, `mpp`, `ucp`, `acp`, `card.stripe`, `card.lithic`), `linkhash.provo.mandates.ap2` and `linkhash.provo.spec.<module>`, each through its `__all__`.
- **`linkhash.core.services`**: an agent's instance at a hosted policy engine, for code that holds it itself: `Instance`, and its key in a `KeyFile` or a store of yours (`InstanceKeys`, `InstanceKey`), such as a KMS's. `policy(url=…, instance_key=…)` takes such a store in place of a file's path. Applications don't need the rest: `policy(url=…)` makes the instance for you, and `vault(url=…, policy=…, instrument=…)` uses that policy's ([the protocol](../specs/linkhash-service-protocol.md)).

Three modules are importable but carry no stability promise: any name in them may change or go in any release. An agent's code shouldn't depend on them:

- **`linkhash.core.services.protocol`**: the rest of the protocol's client, for domain libraries.
- **`linkhash.provo.services`**: the payments part of the protocol's client: the engine as a payments policy's decider, and helpers that read receipts and chains.
- **`linkhash.provo.sdk_tables`**: the tables the SDK checker compares with the installed SDKs.

A module or name that starts with an underscore (`linkhash.provo._internal`, `spec._holds`) is internal: it may change in any release. Each package's `__version__` is its installed version.

The library is at 0.x: until 1.0, a minor release (0.2 after 0.1) may change the public API. Each change is in the changelog.

## The specs

The specs, in [`specs/`](../specs/), define the formats. This guide explains the library that writes and checks them.

| Spec | What it defines |
|---|---|
| [Provo Receipt Format (PRF 1.0)](../specs/provo-receipt-format.md) | The receipt: every field (§3), how it's hashed, linked and signed (§2, §2.1, with test vectors), and the assurance tiers (§8) |
| [Payment Outcome Vocabulary (POV 1.0)](../specs/provo-outcome-vocabulary.md) | The `outcome` object: statuses (§5), stages (§4), error codes (§7), retry actions (§8), and how each rail's events map to them (§10) |
| [Common Vocabulary](../specs/provo-vocabulary.md) | The entities a payment speaks in: Intent, Offer, Verdict, Attempt, Outcome, Receipt |
| [Linked records 1.0](../specs/linkhash-linked-records.md) | What `linkhash.core` does for a record of any type: sealing and verifying (§2, §4), anchors (§4.1), keys and a key replaced (§4.2), publications (§4.3), an anchor countersigned (§4.4) |

## The config: every field

This is what `provo.setup()` reads ([The config: `provo.setup()`](getting-started.md#the-config-provosetup)).

- **Amounts are strings,** such as `"1"`, never JSON numbers.
- **No key is written in the config.** Each key, such as `receipt_signing_key`, `payer_key`, `secret_key` or `api_key`, is named by where it is: a file, a JSON file's field, or an environment variable. [Getting started](getting-started.md#the-config-provosetup) shows each form.
- **A signer of yours can hold some keys:** a key the rails sign with (`receipt_signing_key`, a `payer_key`), and a `toncenter_api_key`. Your signer might be a KMS's. Write `{"signer": "<ref>"}`, with the key's name in that signer, and pass the signer as `setup(config, keyed_signer=…)` ([Your keys](production.md#your-keys-and-where-they-should-live)). Any other field refuses this form.

| Field | What it is |
|---|---|
| `agent.name` | Required: the agent's name, written to each receipt (`agent.name`). Every client `setup()` makes pays under it |
| `agent.receipt_signing_key` | Provo's own key, 32 bytes in hex, which signs the receipts and pays nothing. Or `{"signer": "<ref>"}` for one your signer holds (`setup(config, keyed_signer=…)`). Leave it out to pass your own receipt signer: `setup(config, signer=…)` |
| `agent.principal` | Who the agent acts for, written to every receipt (`principal`). An opaque id such as `"org:acme"`: at most 200 printable characters, with no spaces. Never a person's name or email, since anyone who reads a receipt sees it. Or `setup(config, principal=…)` |
| `receipts.purpose` | How a payment's purpose (`pay(purpose=…)`) is written. `"hash"`, the default, writes it hashed (`intent.purposeHash`), a plain SHA-256 unless `setup(personal=…)` says otherwise. `"raw"` also writes it as written (`intent.purpose`), beside the hash, for anyone who reads the receipt. `setup()` logs a warning when it's `"raw"` |
| `preferred_rails` | The order `pay()` tries x402 and MPP in, when a seller offers both: `["x402", "mpp"]` unless you say |
| `x402.max_amount_per_payment` | The x402 SDK's own cap, on the tokens it knows: `"$1"` unless you say, `false` for none |
| `x402.networks[].network` | Required: the network's CAIP-2 id. `eip155:…` is EVM, `solana:…` Solana, `tvm:…` TON |
| `x402.networks[].payer_key` | The payer's key, or `{"signer": "<ref>"}` for one your signer holds (`setup(config, keyed_signer=…)`). Leave it out to sign with a signer of yours, one that asks a vault or a KMS: `setup(config, x402_signers={network: signer})` ([Your keys](production.md#your-keys-and-where-they-should-live)) |
| `x402.networks[].rpc_url` | On EVM, a node for a signer that reads the chain, which Permit2 and EIP-2612 need. A vault's wallet reads it too. On Solana, its RPC |
| `x402.networks[].assets` | Tokens outside the SDK's tables, each allowed up to its own cap: `[{address, symbol, decimals, max_amount_per_payment}]`. One with no `max_amount_per_payment` has no cap, since `x402.max_amount_per_payment` covers only the tokens the SDK knows |
| `x402.networks[].toncenter_api_key` | TON, with `payer_key`: the signer Provo makes reads the chain through toncenter. A vault's TON wallet takes it from here too. A signer of your own reads the chain itself. It can be `{"signer": "<ref>"}` too |
| `x402.networks[].toncenter_url` | TON, optional: a toncenter v3 API to use in place of toncenter's own for the network, such as a stand-in's (`"http://127.0.0.1:8081/api/v3"`). The signer gets its host |
| `x402.networks[].batch_settlement` | x402's payment channel on that network, beside `exact`: `deposit_multiplier`, `channel_salt`, `storage_folder` ([Payment channels](channels.md)) |
| `mpp.tempo[].chain_id`, `payer_key`, `token_address` | Required: Tempo's chain, the payer's key (or `{"signer": "<ref>"}`, as x402's), and the token's contract. With `setup(vault=provo.vault(url=…))` the vault holds the key, so `payer_key` must be left out |
| `mpp.tempo[].decimals`, `symbol`, `max_amount_per_payment`, `rpc_url` | 6 decimals unless you say; a symbol for a token outside Provo's table; pympp's cap per payment, in the token; its RPC |
| `mpp.tempo[].session` | What an MPP session may lock up in escrow: `max_deposit`, `top_up_amount` ([Payment channels](channels.md)) |
| `ucp.platform_profile_url` | Your platform's UCP profile, sent as `UCP-Agent` |
| `ucp.transports` | `["rest"]` unless you say. With `"mcp"`, `await provo.apay(endpoint, rails=rails, options=provo.ucp(cart=…, transport="mcp"), …)` checks out at a business's MCP endpoint, and `discover` offers the endpoints its profile names. It pays the endpoint's origin, or `merchant=` (the business's URL) when its MCP server is elsewhere |
| `ucp.business_public_keys` | The business's public keys (its profile's `keys[]`), or a JSON file of them. Its signed checkouts are checked (UCP's AP2 extension) |
| `ucp.finality_by_handler` | How final a completed checkout is, by its instrument's `handler_id`: `{"my_crypto_handler": "irreversible"}`. Any other handler is `reversible_window` |
| `ucp.timeout_seconds`, `acp.timeout_seconds` | Per call |
| `ucp.max_amount_per_payment`, `acp.max_amount_per_payment`, `card.max_amount_per_payment` | The rail's own cap per payment, on every handler, decided before any credential is asked for: `{"USD": "100"}`, and `"default"` for any currency it doesn't name. The default is 100 unless you write one, also when the whole field is left out, and each use of a default is logged with the currency. `false` means no cap |
| `stripe` | The agent's Stripe account, for every rail it takes part in: `secret_key`, and optionally `base_url`, a Stripe API to use in place of Stripe's own, such as a stand-in's |
| `stripe.shared_payment_tokens` | UCP's and ACP's credential step: a Stripe shared payment token for each checkout, from your account. It takes `payment_method_id` (`pm_…`), and optionally `expires_in_seconds` (900). The token is issued to the business's Stripe profile. On UCP, that is the one its `com.stripe.payments` handler names. On ACP, it is `provo.acp(cart=…, merchant="profile_…")` ([ACP](rails/acp.md)) |
| `stripe.issuing` | Stripe Issuing, for the card rail: `{}` to read your cards. To issue them, `can_issue_cards` (`true`) with `cardholder_id` (`ich_…`), and optionally `financial_account_id` (`fa_…`) |
| `lithic` | Lithic, for the card rail: `api_key` and `environment` (`"sandbox"` or `"production"`), and optionally `can_issue_cards` (`true`), `account_token` and `base_url` (a Lithic API to use in place of its environment's) |
| `policy.url` | The address of the hosted policy engine that decides for this agent, and nothing else: no user, password, query or fragment. `provo.policy(url=…)` reads this section, and only when its `url` is the address it was given. `setup()` checks the names, and reads nothing they point to ([A policy engine decides](limits.md#a-policy-engine-decides-policyurl)) |
| `policy.enrollment_token`, `policy.instance_key`, `policy.instrument` | Who is asking the engine: the token its people issued for this agent (a key reference), the file this copy of the agent keeps its own key in, and what pays, as the engine names it. No other name is taken ([A policy engine decides](limits.md#a-policy-engine-decides-policyurl)) |
| `x-…`, any name | Yours: `setup()` skips it, and the schema allows it (below) |

- **Cards are read-only by default.** Without `can_issue_cards`, in `stripe.issuing` or `lithic`, Provo only reads your cards. With it, and a key that can write, `options=provo.card(limit=…, charge=…)` issues and limits cards ([Cards](rails/cards.md)). With both issuers set up, `provo.card(card=…, charge=…)` pays through the one whose card it is.
- **Both checkouts set up:** the option says which pays, `options=provo.ucp(…)` or `options=provo.acp(…)`.
- **Settings of your own:** keep your app's settings in a top-level `x-…` section of the same file. For your editor to check it too, write a schema that extends Provo's, and name it in the file's `"$schema"`:

  ```json
  {"allOf": [{"$ref": "provo-config.schema.json"}], "properties": {"x-my-app": {"type": "object"}}}
  ```

**Your own pieces.** `setup()` takes these beside the config:

| Argument | In place of | What it is |
|---|---|---|
| `signer=` | `agent.receipt_signing_key` | Your receipt signer, a remote one for example ([Your keys](production.md#your-keys-and-where-they-should-live)) |
| `principal=` | `agent.principal` | Who the agent acts for, as an opaque id (`"org:acme"`), written to every receipt |
| `personal=` | the library's `PlainPersonal` (and `receipts.purpose`) | How a payment's purpose and the user's AP2 mandate become receipt content: `provo.SaltedPersonal()`, or your own `kept(kind, value, signer, *, idempotency_key) -> (in_receipt, beside)`. When it is given, the config can't also say `receipts.purpose: "raw"` |
| `x402_signers={network: signer}` | that network's `payer_key` | A signer that asks a vault or a KMS |
| `keyed_signer=` | the keys the config names as `{"signer": "<ref>"}` | A signer that holds those keys by name, behind the interface every key is held behind (`linkhash.core.signers`), a KMS's for example. The config's own keys are held in a `LocalSigner`, so every rail signs through the interface either way |
| `mpp_methods=` | `mpp.tempo` | A function that returns your own pympp methods, made for each payment |
| `auth={"ucp": …, "acp": …}` | nothing | An `httpx.Auth` on that checkout rail's clients, for request signatures or a merchant's API key. It sees a credential step's requests too when they go through that client. A Stripe token's go through a client of their own, so it doesn't see those. It runs from many threads at once, so keep it stateless |
| `business_public_keys=` | `ucp.business_public_keys` | A function of the checkout's URL that returns its business's keys, or `None` for no check. It is read once for each payment, so a key the business rotates is picked up |
| `mcp_client=` | the MCP SDK's `Client(endpoint)` | A function of a business's MCP endpoint that returns your MCP client, with your own transport, headers or auth. `auth=` covers the REST clients only |
| `connections=` | each call's own connections | A `SellerConnections`, an object with `lent()`, which gives each call's async client an httpx transport. x402's and MPP's async clients send to sellers through it, so connections are kept open between calls and shared between rails. The library keeps no pool: what keeps the connections is yours ([Connections to sellers](production.md#connections-to-sellers)) |

Your `credential=` still wins over the config's step. A step of your own can tokenize through the config's client, so that Provo records it: `ucp.tokenize(rails.ucp, url, limit=…)`.

## Names as enums, or as strings

Provo's fixed names are StrEnums, and each member is its own string. `transport=Transport.MCP` and `transport="mcp"` are the same call, and a receipt is the same JSON either way.

- The enums: `provo.Rail` (`X402`, `MPP`, `UCP`, `ACP`, `CARD`), `Transport` (`REST`, `MCP`), `CardIssuer`, `VerdictKind` (`ALLOW`, `DENY`, `ASK`), `PolicyMode` and `SignerKind`.
- Provo hands back members on its objects, such as `discover()`'s offers, an engine's `Decision` and a signer's `kind`. It hands back plain strings in its data, such as receipts and `list_rails()`.
- What a rail's SDK or protocol names, such as a token, a currency, a status or a reason, stays a string, since a newer SDK may add one.

<!-- example:names -->
```python
from linkhash.provo import Rail, VerdictKind

assert Rail.UCP == "ucp" and VerdictKind("deny") is VerdictKind.DENY  # a member is its string
print([str(rail) for rail in Rail])
```
<!-- /example:names -->

## Calls

Most agents need only the first table. Each call links to the section that shows it in a program.

**Paying** (from `provo`):

| Call | What it does | In a program |
|---|---|---|
| `setup(config=None, *, policy, signer=None, mpp_methods=None, x402_signers=None, auth=None, business_public_keys=None, mcp_client=None, vault=None, channels=None, keyed_signer=None, connections=None, principal=None, personal=None)` | Every rail a config sets up, attached with one receipt key and the policy that decides its payments. Returns a `Rails`, to pass as `rails=`. [`setup()` in detail](#setup-in-detail) | [The config: `provo.setup()`](getting-started.md#the-config-provosetup) |
| `pay(to, *, rails, idempotency_key, prev_hash, store=None, options=None, mandates=None, agent_name=None, channel=None, purpose=None)`, `await apay(...)` | One payment. Returns `p`, with its signed receipts. [`pay()` in detail](#pay-in-detail) | [Pay on any rail](getting-started.md#pay-on-any-rail) |
| `x402_signer(keyed_signer, ref, network, *, rpc_url=None, toncenter_api_key=None, toncenter_url=None)`, `tempo_account(keyed_signer, ref)`, `receipt_signer(keyed_signer, ref)` | The SDKs' signers over a signer of the interface, `keyed_signer`, which holds the key by the name `ref`, such as `rails.keyed_signer`. They are the x402 SDK's signer for the network's family (EVM, Solana, TON), pympp's Tempo account, and a receipt signer. Each signs as the SDK's own signer does with the same key. `setup()` pays every rail through them, and your own clients can take them (`x402_signers=`) | [Your keys](production.md#your-keys-and-where-they-should-live) |
| `LocalSigner(seed, *, keys=None, secrets=None)`, `LocalSigner.keys_only(*, keys=None, secrets=None)` (from `linkhash.core.signing`) | Keys in this process's memory, behind the interface. [`LocalSigner` in detail](#localsigner-in-detail) | [Your keys](production.md#your-keys-and-where-they-should-live) |
| `quote(to, *, rails, options=None, mandates=None)`, `await aquote(...)` | What `pay(to)` would pay, without paying: it holds, counts and signs nothing. It tries your options in your order, not by price, each under the policy its rails were set up or attached with, and under the mandates on a UCP checkout under AP2. The first payable one is the quote, and the rest are in `q.alternatives`. Each rail's package has a `quote()` of its own, which asks one merchant through one client you attached, and takes other arguments ([Building blocks](#calls)) | [Pay on any rail](getting-started.md#pay-on-any-rail) |
| `NO_POLICY` | Pays with no policy, when given as `policy=` to `setup()` or a rail's `attach()`. `policy=` is required, so paying with no limits is always written down | [Your own limits](limits.md#how-it-works) |
| `PlainPersonal(raw=False)`, `SaltedPersonal(raw=False)`, `Personal` | How a payment's purpose and the user's AP2 mandate become receipt content, for `setup(personal=…)`. [`Personal` in detail](#personal-in-detail) | [The purpose, hashed](concepts.md#the-purpose-hashed), [Where the mandate goes](mandates.md#where-the-mandate-goes) |
| `http(url, method=, headers=, params=, json=, data=, timeout=, max_bytes=)` | A `to` that's not a plain GET. `max_bytes` is the most of the seller's answer read on x402 and MPP, 64 MiB by default (`p.response.truncated`) | [Pay on any rail](getting-started.md#pay-on-any-rail) |
| `"x402"`, `"mpp"` | As `options=`: pay only over that rail, whatever else the seller offers | [MPP](rails/mpp.md) |
| `ucp(*, cart=None, checkout=None, credential=None, profile=None, transport=None, merchant=None, credential_provider=None)` | As `options=`: a UCP checkout to open (`cart=`, with the instrument in `payment.instruments`), or one opened already (`checkout=`, or its quote). `credential=` is your step, else the config's. `transport="mcp"` (with `apay`) checks out at the business's MCP endpoint. Under UCP's AP2 extension, `credential_provider=` is your provider's id, whom the payment mandate is for, and your step is given it: `step(checkout, payment_mandate)` ([A UCP checkout under the user's mandates](mandates.md#a-ucp-checkout-under-the-users-mandates)) | [UCP](rails/ucp.md) |
| `acp(*, cart=None, checkout=None, credential=None, merchant=None)` | As `options=`: an ACP checkout. `merchant=` is the merchant's Stripe profile (`profile_…`), which the config's Stripe token is issued to. Your own `credential=` step doesn't use it | [ACP](rails/acp.md) |
| `card(card=None, *, charge, limit=None, merchant=None, keep_open=False)` | As `options=`: the card that pays, or a list of the cards that may, tried one by one with the most locked first. `charge` is your step, in which the merchant charges the card; its answer is `p.response`. With `limit=` (a `Money`), Provo limits the card, or issues one, for this purchase | [Cards](rails/cards.md) |
| `discover(url, *, rails, …)`, `await adiscover(...)` | Which of your rails can pay this counterparty: a 402's in your order, else UCP first, then ACP and cards. Each is a `RailOffer` with its evidence (`"402"`, `"profile"`, `"caller"`). Pays nothing | [A merchant your agent finds](found-merchants.md) |
| `capabilities(rail=None)` | What each rail's adapter supports: a fixed table | [The rails](rails/README.md) |
| `read_key(ref, *, base=None, where="the key")` | Reads a key, or any secret, from where a reference (a `KeyRef`) says it is: a file, a JSON file's field, or an environment variable, as `setup()` reads the config's own keys. For a config section of your own (`x-…`) | [The config: every field](#the-config-every-field) |
| `offered_rails(response)` | The rails named by a 402 you already have | [MPP](rails/mpp.md) |

`rails=` takes what `setup()` returned, or a list of the clients you attached, in order (the type `RailsGiven`). `ucp()` and `acp()` return a `CheckoutOption`, and `card()` a `CardOption`. `options=` takes them, `"x402"` and `"mpp"`, one or a list (each a `PaymentOption`). All three also take `payee=` and `instrument=`: who is paid and with what, as the user's mandate names them. By default, each rail's own ([AP2 mandates](mandates.md#reference)).

How `pay()` goes through your options ([Pay on any rail](getting-started.md#pay-on-any-rail)):

- It tries them in your order, with no quote first, each try under your one idempotency key, until one pays.
- A refusal by your policies or mandates is that try's receipt (`policy_blocked`), and then it tries the next.
- If the last try was refused, it raises `PolicyBlocked`, with every receipt on `e.payment`.

`quote()` asks the URL rails' merchant once. A quote opens a checkout, or reads the one named, and `q.checkout` is its id. A UCP quote checks what `complete` would.

**What you get back:**

| Object | What it holds |
|---|---|
| `p`, the payment | `p.receipts`, `p.receipt` (the last), `p.ok`, `p.raise_for_status()`, `p.response`, `p.checkout`, `p.error`, `p.rail`, `p.channel`, `p.mandate` (the AP2 presentation it paid under, open and closed, in a `mandate()` block, else `None`). `p.receipts` is every receipt the call made, in chain order, so save them all. There is one for each option tried, and a channel's first request makes two. A seller that can't be reached is no payment: there is no receipt (`p.receipts` is empty), `p.error` says what ended it, `p.ok` is false, and `p.raise_for_status()` raises that error. The full table is in [Pay on any rail](getting-started.md#pay-on-any-rail) |
| `Receipt` | `.status`, `.error`, `.outcome` (the receipt's `outcome` object as a dict, with its camelCase keys, not an `Outcome`), `.receipt_hash`, `.prev_hash`, `.receipt_id`, `.idempotency_key`, `.to_dict()` (the JSON to save). `.beside` is what `setup(personal=…)` kept beside it, by kind (`{"purpose": …, "mandate": …}`), else `None`. `.full_rail_detail` is the rail's detail in full when the receipt was over 64 KiB and names that detail by its hash alone (`railDetail.omitted`): keep it beside the receipt to show it later. Else `None`. `.replaced(data)` is the same receipt with new data, such as a countersignature added, keeping what is beside it. `SCHEMA_VERSION` is the version receipts are written in, `"prf/1.0"`. The whole receipt: [What the receipt says](concepts.md#what-the-receipt-says) |
| `Outcome` | `.status`, `.stage`, `.error` (an `OutcomeError`, with its `ErrorCode` and `RetryAction`), `.finality_class` (a `FinalityClass`) and, for a `pending` payment, `.pending_reason` (a `PendingReason`): POV's outcome ([POV](../specs/provo-outcome-vocabulary.md)) |
| `Quote` | `status` (a `QuoteStatus`), `payable`, `rail`, `offer`, `verdict`, `error`, `allowed`, `alternatives`, `checkout`, `to_dict()` |
| `Reply`, the payment's reply (`p.response`) | `.status_code` (an HTTP reply's, else `None`), `.headers`, `.text`, `.json()` (the body as data), and `.raw`. `.raw` is its client's own object: requests' or httpx's response, an MCP tool's result, or your card step's answer. It is `None` when no reply came |
| `Rails` | What `setup()` returns. [`Rails` in detail](#rails-in-detail) |

**Your limits:**

- `policy(...)` is given to `setup()` or to a rail's `attach()` as `policy=` ([Reference](limits.md#reference)).
- `mandate(...)` is passed to `pay()` as `mandates=`, or opened as a block ([Reference](mandates.md#reference)).
- `policy(url=…)` is the policy a hosted policy engine holds for the agent, by the engine's address. The library alone reaches it ([A policy engine decides](limits.md#a-policy-engine-decides-policyurl)).
- `vault(url=…, policy=…, instrument=…)` is the hosted vault that holds the payment keys and signs for the agent. `vault(countersign_url=…, policy=…)` is one that checks and countersigns what the agent signs with its own keys. `.signs_for_agent` says which it is. After a restart, `.remember_channel(deposit_receipt)` tells it of a payment channel left open, on x402 or MPP, that isn't paid by its id from a store ([Payment channels](channels.md)). `timeout=` is how long to wait for the vault, 5 seconds by default. `send=` is a transport of your own in place of HTTP. `pay_when_unreachable=True`, with `countersign_url` alone, pays while the vault can't be reached. Its policy is `policy(url=…)`'s ([A vault](production.md#your-keys-and-where-they-should-live)). LinkHash's hosted services aren't open yet: [join the waitlist](https://www.linkhash.ai/#join) and we'll notify you when they're ready.

**Checking:**

| Call | What it does | In a program |
|---|---|---|
| `verify(receipts, public_keys, *, checks=None, continue_from=(), schema=True, types=(), policy_service_keys=(), vaults=(), links=True, anchors=None, one_chain_per_key=False, publications=None, unsigned_policies=(), chains_ending_under_replaced_keys=False)` | The chain's hashes, signatures and links, and every rail's own checks. Returns a `Report`. [`verify()` in detail](#verify-in-detail) | [Checking receipts](your-chain.md#checking-receipts) |
| `load_public_key(path_or_pem)`, `public_key_pem(public_key)` | A public key read from a PEM file or from its text, for `verify()`, and a key written as PEM, the form to share it in: `Path("agent.pub").write_text(provo.public_key_pem(rails.signer.public_key()))`. From `linkhash.core` | [Getting started](getting-started.md#quickstart-in-5-minutes) |
| `seal(body, prev_hash, signer)` | Links a receipt you built yourself to the one before it, hashes it and signs it, as the rails do. For a rail adapter of your own ([Adding a rail](adding-a-rail.md)) | [Adding a rail](adding-a-rail.md) |
| `anchor(receipts, signer, *, prev=None)` | The anchor that closes a window of a chain: its next receipts after the last anchor's, in order, under one Merkle root. `signer` is the receipt key that signed the window's last receipt. `prev` is the anchor before it, `None` for the chain's first. Keep what it returns beside the receipts. It raises `ValueError` for an empty window, receipts that aren't consecutive, or a last receipt another key signed | [Anchors](your-chain.md#anchors-so-the-newest-receipts-cant-be-removed-unseen) |
| `check_written(publications, publisher, rpc_url)` | Whether a chain's publication records were written to their medium as they say. Returns a `Written`, and never raises. [`check_written()` in detail](#check_written-in-detail) | [Publications](your-chain.md#publications-so-nobody-you-included-can-rewrite-it) |
| `check_on_chain(receipts, *, rpc, toncenter_api_key=None, scan_wallets=True, …)` | Whether the transaction each settled receipt names moved what it says, and transfers no receipt names: an `OnChainReport`. A payment channel's settled receipts are listed as unchecked | [Checking receipts](your-chain.md#checking-receipts) |
| `check_chain(receipts, *, issuer_keys, credits=None, mandates=None)` (from `linkhash.provo.mandates.ap2`) | A chain against its AP2 mandates, with the issuers' keys only, and the mandates kept beside the receipts (`mandates={receiptId: presentation}`). A receipt with neither isn't checked, and the report's `unchecked` says so | [What to check, and what Provo can't](mandates.md#what-to-check-and-what-provo-cant) |
| `check_refunds(receipts, *, stripe_client=None, lithic_client=None, ucp_http=None, acp_orders=None, progress=None)` | What came back after each payment, such as refunds and disputes, read-only: a `RefundReport` | [Money that came back: refunds and disputes](your-chain.md#money-that-came-back-refunds-and-disputes) |
| `provo pov-conformance MODULE:FUNCTION VECTORS.json…` | Checks a rail adapter's mapping against POV's reference vectors, [`specs/pov-vectors/`](../specs/pov-vectors/). [`provo pov-conformance` in detail](#provo-pov-conformance-in-detail) | [POV §12](../specs/provo-outcome-vocabulary.md#12-versioning-and-governance) |
| `provo verify FILE --receipt-signer-key KEY …`, `provo ledger FILE` | The same checks from the shell. `provo ledger` lists what was paid. [`provo verify` in detail](#provo-verify-in-detail) | [Checking receipts](your-chain.md#checking-receipts) |

**Open receipts** (`settlement_unknown`, `pending`):

| Call | What it does | In a program |
|---|---|---|
| `rails.resolve(receipt, *, prev_hash)` | Asks the receipt's own rail how it ended, and returns the new receipt, or `None` when the rail can't say yet. Never pays again. Raises `ValueError` for an x402 or MPP receipt that records no amount (on x402, only once the chain shows the payment went through), for a payment channel's receipt, which `resolve_channel()` or `resolve_session()` closes, for a network, checkout or card issuer the config doesn't set up, and for an MPP chain neither the config nor pympp has a node for | [Open receipts: closing them](your-chain.md#open-receipts-closing-them) |
| `resolve(receipt, *, prev_hash, signer, …)` (each rail's) | The same, rail by rail. x402's (`config=X402Config(…)`) and MPP's (`config=MPPConfig(…)`) read the chain. x402's takes `rpc` (`{CAIP-2 network: RPC URL}`), `toncenter_api_key`, `toncenter_url` (a toncenter v3 API in place of toncenter's own), `log_window_blocks` (100, since public nodes cap `eth_getLogs` ranges) and `assets`. MPP's takes `rpc`, `log_range` and `assets`. ACP's and UCP's ask the merchant through your client (`http=`; UCP's also `finality=`), and `await aresolve(…)` does so through an async one. A card's asks its issuer: `card.stripe.resolve(…, stripe_client=)`, `card.lithic.resolve(…, lithic_client=)` | [Lost replies: `resolve()`](rails/x402.md#lost-replies-resolve) |
| `resolve_channel(receipts, *, prev_hash, signer, config=None, channel=None, vault=None)` (x402), `resolve_session(receipts, *, prev_hash, signer, config=None, channel=None, vault=None)` (MPP) | What a payment channel's escrow did since your receipts, read from the chain. Given a `vault(…)`, the vault that authorized the deposit countersigns the settled receipts it finds | [Batch settlement: a payment channel, a receipt per money movement](rails/x402.md#batch-settlement-a-payment-channel-a-receipt-per-money-movement), [MPP](rails/mpp.md) |

**Building blocks** (each rail's package; [Pay through x402](rails/x402.md#pay-through-x402) and on):

| Call | What it does |
|---|---|
| `attach(signer, client, session=None, *, policy, assets=None, sdk_spend_controls=True, vault=None, rpc=None, **http_options)` | Attaches Provo to your x402 client, and returns what you pay through: a `requests.Session` for `x402ClientSync`, an `httpx.AsyncClient` for `x402Client`. Its parameters are below. Each rail has its own `attach`, and each asks for `policy` by name: `mpp.attach`, `mpp.session`, `mpp.session_transport`, `acp.attach`, `ucp.attach`, `ucp.attach_mcp`, `card.stripe.attach`, `card.lithic.attach`. The checkout and card rails' `max_amount_per_payment=` is the config's cap (`{"USD": "100"}`), or a `Cap` |
| `payment(*, agent_name, idempotency_key, prev_hash, mandate_ref=None, payee=None, instrument=None, purpose=None, principal=None, personal=None)` (also `provo.payment`) | A `with` block for one paid request, the same on every rail. [`payment()` in detail](#payment-in-detail) |
| `quote(session, url, *, method="GET", payee=None, instrument=None, **request_options)` (x402; `aquote` for httpx) | The price, without paying ([Asking the price first: `quote()`](rails/x402.md#asking-the-price-first-quote)). MPP: `aquote(http, url)`. ACP and UCP: `quote(http, session_id)` and `aquote`. Cards: `cards.quote()`, always `unsupported` |
| `mpp.session(signer, *, account, policy, assets=None, vault=None, **manager_options)` | pympp's session manager on Provo's transport, for `apay(url, rails=[session])` ([MPP](rails/mpp.md)) |
| `ucp.tokenize(http, url="/tokenize", *, limit=None, headers=None, **fields)`, `acp.delegate_payment(http, url="/agentic_commerce/delegate_payment", *, payment_method, merchant_id, limit=None, expires_in=900, payment_data=None, headers=None, **fields)` | The protocols' own credential steps. `headers` go with the request, such as your provider's API key |
| `ucp.issue_shared_payment_token(client, *, key, payment_method, seller=None, limit=None, expires_in=900, base_url=None)`, `acp.issue_shared_payment_token(client, *, key, payment_method, merchant, limit=None, expires_in=900, payment_data=None, base_url=None)`, `ucp.business_profile(checkout)` | A Stripe shared payment token from your Stripe account for each checkout, and the Stripe profile a checkout's handler names ([ACP](rails/acp.md)). `key` is your Stripe key, or a `TokenIssuer`: anything with `issue(fields) -> token`, such as a vault that holds the key |
| `ucp.read_checkout(body)` | A business's answer, read as UCP's SDK reads a checkout: `(ucp-sdk's Checkout, None)`, or `(None, why)`. `why` gives each field's place and UCP's schema's error, never a value. Provo pays, quotes and settles only what it reads as a checkout |

x402's `attach` takes:

| Parameter | What it does |
|---|---|
| `signer` | Signs your receipts: `LocalSigner(seed)` (32 bytes), or any object with `kind`, `fingerprint`, `public_key()` and `sign(bytes)`, a KMS for example. `kind` is a `SignerKind`, `"local"` or `"remote"`. `receipt_signer(keys, ref)` makes one over a signer of the interface. `apay()` awaits its `asign(bytes)` where it has one, and otherwise calls `sign()` on a thread, or in place for a `LocalSigner` |
| `client` | Your `x402ClientSync` or `x402Client`, with your schemes registered and any SDK spend controls set |
| `session` | requests only: your own plain `requests.Session`. Its headers, auth and settings stay, and its `https://` adapter's retries and pool sizes carry over to the paying one. One the SDK already wrapped raises `TypeError`. With httpx, `attach` builds the client, since the SDK can't wrap an existing one, so pass its options instead |
| `policy` | Required, by name: what decides every payment made through this client. Give it what `policy()` returned, a list of them in the order they decide, or `NO_POLICY` to pay with none ([Your own limits](limits.md)) |
| `assets` | Tokens outside the SDK's tables: `{address: (symbol, decimals)}` |
| `sdk_spend_controls` | `False` turns the SDK's own controls off |
| `vault` | What `provo.vault()` made, which `setup(vault=…)` passes. Each payment, once signed and before it's sent, is checked by the vault, and one it won't countersign isn't sent ([A vault](production.md#your-keys-and-where-they-should-live)) |
| `rpc` | `{network: RPC URL}`, which `setup()` passes from each network's `rpc_url`. When a facilitator's dry run fails, the payer's balance is read there, so too little money (`insufficient_funds`) is told apart from any other refusal |
| `**http_options` | requests: the SDK's adapter options, such as `max_retries`. httpx: `httpx.AsyncClient` options, such as `timeout=60`, and the transport's options (`verify`, `cert`, `http2`, `limits`, `proxy`, `retries`, …). These go to the transport under the payment's, or to your own `transport=`. `mounts=` would send requests around the payment, so it raises `TypeError`. Like any httpx client given a transport, it reads no proxy from the environment, so pass `proxy=` |

**Errors** (from `provo`). Each refusal by a policy, a mandate or a cap carries its receipt as `e.payment.receipt`. Any other error that ends a `pay()` or `apay()` call after an option was tried carries the receipts made so far, as `e.payment`.

- Every error the libraries define is a `LinkHashError`: `provo.LinkHashError` is the same class as `linkhash.core.LinkHashError`. So `except provo.LinkHashError` catches any of them.
- Many are also the built-in class they read as: `PolicyBlocked` and `PolicyServiceError` are `RuntimeError`s, and `NotTaken` and `ReceiptTooLarge` are `ValueError`s. The rest, such as `NoRailOffered` and `DecisionTokenFailed`, are `LinkHashError`s alone.
- A wrong argument is a plain `TypeError` or `ValueError`.

| Error | When |
|---|---|
| `PolicyBlocked` | A policy refused the payment before anything was sent, or the rail's own cap did, such as the x402 SDK's spend controls or pympp's `max_amount` |
| `PriceExceeded` | A `PolicyBlocked`: the price is above the payment's own ceiling (for `pay(q)`, the quoted price), checked before any policy. Nothing was signed. Its receipt is `failed` · `price_exceeded` · `authorize` (`raise_ceiling_or_abort`): quote again, or decide on the higher price |
| `PolicyUnavailable` | A `PolicyBlocked`: a policy's engine couldn't answer, so nothing was decided or sent. Its receipt is `failed` · `policy_unavailable` (`retry_later`). Pay again under the same idempotency key once the engine answers |
| `MandateViolation` | A `PolicyBlocked` from the user's AP2 mandate (a UCP checkout under AP2) |
| `ucp.MandateRequired` | A UCP checkout under the AP2 extension, paid with no mandate, or before its mandates were closed. No token is asked for and `complete` isn't sent (receipt `failed`, `validation_failed`) |
| `ApprovalRequired` | A policy asked for a person's approval. The receipt is `pending` (`human_approval`) |
| `PaymentNotSettled` | From `p.raise_for_status()`, when the payment failed, or may have (`settlement_unknown`) |
| `NoRailOffered` | The merchant takes none of your options. There is no receipt. `e.offered` says what its 402 does speak, and `e.reasons` why each option was passed over |
| `NotTaken` | A credential step can't pay this merchant, because its provider isn't the step's. It is raised before anything is issued, and `pay()` moves to your next option. A `ValueError`; a step of yours may raise it too |
| `QuoteNotPayable` | A quote that can't be paid, or has expired |
| `ChannelRefused` | A payment through a named channel that wasn't made: the channel is closed, unknown here, another seller's, or holds too little. A channel cited by its id is never topped up. Nothing was signed. `e.payment` has the receipt when the seller was asked, and `e.channel` the channel's id |
| `PolicyServiceError` | A hosted service, such as a policy engine or a vault, failed a request: it couldn't be reached, refused it, or sent an answer that doesn't check. A `RuntimeError`. During a payment, the policy's failure is a refusal instead (`PolicyUnavailable`) |
| `EngineUnavailable` | A `PolicyServiceError`: a policy engine couldn't answer. Nothing was decided, so ask again under the same idempotency key. A `Decider` of your own may raise it too, and the payment is then `PolicyUnavailable` |
| `IntegrationError` (from `linkhash.provo`) | `policy(url=…)`: the policy engine turned this agent away as it is set up, and `e.code` is the engine's code for why. During a payment it is a refusal instead (`engine_error: IntegrationError`). An engine that couldn't answer is `PolicyUnavailable` |
| `SignerRefused`, `SignerUnavailable` (from `linkhash.core.signers`) | A `KeyedSigner` can't use the key, or didn't sign this time and may if asked again |
| `InvalidRecordSignature` (from `linkhash.core.signing`) | A receipt signer returned a signature its own public key doesn't verify, so nothing was sealed |
| `NoPaymentBlock` | An attached MPP, ACP or UCP client asked to pay where no `payment()` block is open. x402 raises its SDK's `PaymentError` instead, and cards a plain `RuntimeError` |
| `ReceiptNotKept` | `pay(store=…)`: the store couldn't keep a receipt, or kept it and it isn't signed yet. The payment it records stands (`e.payment`) |
| `OnePaymentPerBlock` | A second payment in one block (MPP, ACP, UCP, cards). x402 raises its SDK's `PaymentError` instead |
| `ucp.MerchantAuthorizationInvalid` | The business's signature on a UCP checkout didn't hold, so `complete` isn't sent |
| `ReceiptTooLarge` | A receipt that would be over 64 KiB even with its rail's detail named by its hash alone, so it isn't signed. A `ValueError` |
| `DecisionTokenFailed` | The decision token the agent's key signed for a local policy doesn't verify. `pay()` doesn't raise it: the payment is refused, as `PolicyBlocked` with the reason `decision_token_failed: DecisionTokenFailed` |
| `SdkChanged` | A rail's SDK doesn't work the way Provo reads it, such as pytempo's signing step: install the version Provo is tested against ([Pinned SDK versions](#pinned-sdk-versions)). A `RuntimeError` |
| `TypeError`, `ValueError` | A mistyped argument, or a config field that's wrong, before anything is sent |

**Token decimals.** Amounts are exact at any number of decimals: receipts carry decimal strings, never floats. Provo takes decimals from the x402 SDK's token tables:

<!-- x402-tokens:start -->
From x402 2.28.0's token tables (`packages/linkhash-provo/scripts/x402_token_table.py`; a test fails when the SDK changes them).

| Network (CAIP-2) | v1 name | Token | Decimals |
|---|---|---|---|
| `eip155:8453` | `base` | USDC | 6 |
| `eip155:84532` | `base-sepolia` | USDC | 6 |
| `eip155:1` | `ethereum` | USDC | 6 |
| `eip155:43114` | `avalanche` | USDC | 6 |
| `eip155:4326` | `megaeth` | MegaUSD | 18 |
| `eip155:143` | `monad` | USDC | 6 |
| `eip155:10143` | `monad-testnet` | USDC | 6 |
| `eip155:988` | `stable` | USDT0 | 6 |
| `eip155:2201` | `stable-testnet` | USDT0 | 6 |
| `eip155:137` | `polygon` | USDC | 6 |
| `eip155:42161` |  | USDC | 6 |
| `eip155:421614` |  | USDC | 6 |
| `eip155:31612` |  | mUSD | 18 |
| `eip155:31611` |  | mUSD | 18 |
| `eip155:723487` |  | SBC | 6 |
| `eip155:72344` |  | SBC | 6 |
| `eip155:36900` |  | USDC.e | 6 |
| `eip155:190415` |  | USDC.e | 6 |
| `eip155:181228` |  | USDC.e | 6 |
| `eip155:50` |  | USDC | 6 |
| `eip155:51` |  | USDC | 6 |
| `eip155:38833` |  | USDC | 6 |
| `eip155:14` | `flare` | USDT0 | 6 |
| `eip155:42220` | `celo` | USDC | 6 |
| `eip155:42220` | `celo` | USDT | 6 |
| `eip155:42220` | `celo` | USAT | 6 |
| `eip155:11142220` |  | USDC | 6 |
| `eip155:1329` | `sei` | USDC | 6 |
| `eip155:1328` | `sei-testnet` | USDC | 6 |
| `eip155:5042` |  | USDC | 6 |
| `eip155:5042002` |  | USDC | 6 |
| `eip155:4663` |  | USDG | 6 |
| `eip155:43111` | `hemi` | USDC.e | 6 |
| `eip155:743111` | `hemi-testnet` | USDC.e | 6 |
| `solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp` | `solana` | USDC | 6 |
| `solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp` | `solana` | USDT | 6 |
| `solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp` | `solana` | USDG | 6 |
| `solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp` | `solana` | PYUSD | 6 |
| `solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp` | `solana` | CASH | 6 |
| `solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1` | `solana-devnet` | USDC | 6 |
| `solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1` | `solana-devnet` | USDG | 6 |
| `solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1` | `solana-devnet` | PYUSD | 6 |
| `solana:4uhcVJyU9pJkvQyS88uRDiswHXSCkY3z` | `solana-testnet` | USDC | 6 |
| `solana:4uhcVJyU9pJkvQyS88uRDiswHXSCkY3z` | `solana-testnet` | USDG | 6 |
| `solana:4uhcVJyU9pJkvQyS88uRDiswHXSCkY3z` | `solana-testnet` | PYUSD | 6 |
| `tvm:-239` |  | USDT | 6 |
| `tvm:-3` |  | USDT | 6 |
<!-- x402-tokens:end -->

## Calls in detail

What the tables in [Calls](#calls) leave out, call by call.

### `setup()` in detail

- **`policy` is required, by name.** Give it what `policy()` returned, a list of policies in the order they decide, or `NO_POLICY`. Leaving it out is a `TypeError`, and so is the same policy twice in a list.
- **With no config,** it reads `$PROVO_CONFIG`, else `./provo.json`, else `~/.provo/config.json`, and logs the file it read at INFO, on the `linkhash.provo` logger.
- **`channels`:** where payment channels named by id are kept, a store that processes share ([A channel by its id](channels.md#a-channel-by-its-id-from-any-process)).
- **`connections`:** what the async clients send to sellers through ([Your own pieces](#the-config-every-field)).

### `pay()` in detail

- **`to`** is a merchant or a quote.
  - A merchant: your options are tried in your order, with no quote, until one pays.
  - A quote: on x402 and MPP, its own terms are signed, without asking the seller again. A checkout's is read from the business again, then paid. Its price is the payment's own ceiling. A price above it is `failed` · `price_exceeded`, and raises `PriceExceeded`.
- **`purpose`:** what the payment is for, at most 1024 characters. Each receipt carries it hashed (`intent.purposeHash`), as `setup(personal=…)` makes it ([The purpose, hashed](concepts.md#the-purpose-hashed)). It is written as given too when the config's `receipts.purpose` is `"raw"`.
- **Attempt numbers.** Each try's receipts carry its number, `attempt.attemptNo`: 1, 2, 3… in the order this call tried them. A second call under the same key starts at 1 again, since the library keeps nothing between calls.
- **It takes no policy.** The policy its rails were set up or attached with decides it, and `pay(policy=…)` is a `TypeError`.
- **`store`** goes in place of `prev_hash`. Give one or the other: both raise `ValueError`, and neither raises `TypeError`.
- **A store,** with rails from `setup()`, is a `ReceiptStore` that keeps a chain several payments add to at once ([One chain, payments at once](production.md#many-instances-processes-and-machines)). A store with the optional `beside(receipt_id, values)` is given what is kept beside each receipt, once the receipt is kept.
- **`channel`:** `"new"` opens a payment channel, and an id (`p.channel`) pays through one by voucher. It raises `ChannelRefused` for a channel that is closed, unknown, another seller's, or short of funds.
- **Sync and async.** Given rails from `setup()`, `pay()` is `apay()` run to completion, with MPP among its rails, and `quote()` is `aquote()`. A card among the options is paid in the same call, through its own sync client. Sync clients you attached pay on `pay()`'s own path.
- **Refused before the merchant is asked anything,** with `TypeError`, wherever the option is in your list: a card given to `apay()` or `aquote()`, and a client you attached of the wrong kind, async for `pay()` or sync for `apay()`.
- **What `apay()` awaits,** for x402 and MPP charges:
  - the hosted policy engine, when given by address, and for x402 the vault too. An MPP payment waits for the vault on the loop, except by its Stripe method;
  - a receipt key that has `asign(message)`;
  - a store's `anewest`, `aappend`, `asigned` and `acountersigned`, where it has them. A store's methods without an async form are called on a thread.

### `LocalSigner` in detail

- **What it holds:** the receipt key (`seed`, named `"receipt"`), more keys by name (`keys={name: 32-byte private key}`, secp256k1 or Ed25519 as each use asks), and secrets (`secrets={name: text}`). `keys_only` holds no receipt key.
- **For receipts:** `sign(message)` and `public_key()`.
- **By name:** `sign_with(ref, curve, data, context)`, `public_key_of(ref, curve)`, `secret(ref)` and `backend_of(ref)`.
- **secp256k1** needs `pip install "linkhash[secp256k1]"`.

### `Personal` in detail

- **`PlainPersonal`** is the default. `purposeHash` is a plain SHA-256 (`PlainPersonal.hash(purpose)`).
- **`SaltedPersonal`** salts each payment's hash apart, with the receipt key's Ed25519 signature over `linkhash purpose salt/2`, a line break and the payment's idempotency key (`.hash(purpose, signer, idempotency_key=…)` or `.hash(purpose, salt=…)`, and `.salt(signer, idempotency_key)`). It keeps the purpose and its payment's salt beside each receipt (`receipt.beside`), the salt in hex. `salt_holds(salt, public_key, idempotency_key)` checks a salt shown. It and `.hash()` take the salt as bytes: `bytes.fromhex(…)` of the one kept.
- **A user's AP2 mandate.** `PlainPersonal` writes it inside the receipt (`intent.mandate`), with a warning once per process. `SaltedPersonal` keeps it beside the receipt: `intent.mandate` is `null`, and the mandate is in `receipt.beside["mandate"]`.
- **`Personal`** is the interface: `kept(kind, value, signer, *, idempotency_key) -> (in_receipt, beside)`, where kind is `"purpose"` or `"mandate"` and `idempotency_key` is the payment's.
- **`raw=True`** writes the purpose as given too.

### `verify()` in detail

**Keys.**

- **`public_keys`:** each key on its own is one agent's. An agent whose key was replaced gives its keys as a list, oldest first: `[[old, new], another_agent]`. Its chain carries on under the new key and takes no other agent's key, and the old key signs nothing after the new one has ([A rotated key](your-chain.md#many-instances-and-a-rotated-key)).
- **A chain that ends under a replaced key fails** by default: its newest receipt is signed by an agent's key with a later key given, so whoever kept the old key could have started it after the change. `chains_ending_under_replaced_keys=True` allows it, for chains you know ended before the change.
- **`one_chain_per_key=True`** refuses a second chain signed with any of the same agent's keys: one agent, one ledger. So a whole chain left out can't hide behind another. By default an agent may have many chains.

**What else it checks.**

- **`checks=`:** the checks beside the payment checks. By default (`None`), every rail's own: x402's, MPP's, ACP's, UCP's and the card rail's. Each reads only its rail's receipts, and none needs its rail's SDK, except to check a payment channel's vouchers (`x402[evm]` for x402's, `pympp[tempo]` for MPP's). Without it, `verify` raises `ImportError`, and says nothing of the receipts. Give a list to run exactly those, such as `checks=[X402Checks(), MandateChecks(…)]`, or `checks=()` for none. `Report.rail_checks` names the checks that ran: `("x402", "mpp", "acp", "ucp", "card")` by default.
- **No receipts fails.** An empty list, or a file with no receipts, proves nothing, so `ok` is false with the error `no receipts: nothing was checked`.
- **`anchors=`:** the anchors kept beside the receipts. `provo.anchor(receipts, signer, prev=…)` closes a window of a chain. A receipt removed from an anchored window is caught, the newest included. `Report.anchors`, `anchored` and `unanchored` say what the anchors cover ([Anchors](your-chain.md#anchors-so-the-newest-receipts-cant-be-removed-unseen)).
- **`publications=`:** one chain's publication records (`linkhash-publication/1.0`), from the service that publishes its anchors, with its anchors in `anchors=` ([Publications](your-chain.md#publications-so-nobody-you-included-can-rewrite-it)).
  - The records must run on with none missing, and each proof must put a given anchor under its record's top hash.
  - `Report.publications` says how many hold, `published` how many receipts they cover, and `unpublished` how many aren't under the newest published anchor.
  - It reads no medium. That is `check_written`'s job.
- **`links=False`** checks each receipt on its own, for a receipt shown apart from its chain: unedited, signed by a key you gave, its verdict and its tokens. The links aren't followed, so nothing is said of what's missing, and `Report.chains` is 0.
- **`continue_from=`:** the receipt hashes an export may start after, one per chain, with `"genesis"` among them to allow new chains. With `anchors=`, also the root of the newest anchor checked before, which the given anchors carry on from. With `publications=`, also the top hash of the newest publication checked before.
- **`schema=False`** checks only what PRF's algorithm reads.
- **`types=`:** other linked record types the chains hold beside receipts, each read by its own type.

**Policy services' decisions: `policy_service_keys=` and `unsigned_policies=`.**

- **`policy_service_keys=`** are the keys of the policy services whose decisions you trust. Give the decision keys the engine publishes at `GET /v1/jwks`, as it publishes them or read by `engine_key_history()` (an `EngineKeyHistory`), or plain public keys.
- **The published form** is `{"keys": [{"kid", "x", "use": "decisions", "status", "retiredAt"?, "leakedFrom"?}, …]}`, every decision key the engine has had; `linkhash.core.engine_key_history.engine_key_history()` reads it. Only keys whose `use` is `decisions` are read, and `verify` raises `ValueError` when none is.
- An `enforce` or `shadow` decision's token checks against these keys alone. A `local` decision's token checks against the receipt's own key.
- **A key with its history is held to it.**
  - A retired key's token checks only when it was issued (`iat`) before the key's `retiredAt`.
  - A leaked key's token never checks, whatever its `iat`, since whoever holds the key writes the `iat`.
  - A plain key's token checks as an active key's does.
- **With `policy_service_keys=` given,** an `enforce` or `shadow` decision that names its policy must carry a token, unless its policy is in `unsigned_policies=`, the ids of policies known not to sign. Those pass, and are counted in `Report.unsigned` (`{policyId: receipts}`), never taken as the service's word.
- **With no `policy_service_keys=`,** nothing is asked of such decisions, and `Report.unsigned` counts every one with no token.

**Vaults' countersignatures: `vaults=`.**

- **Give each vault's identity key,** in hex or as a key, or the vault's key history, as the vault's operator publishes it: `{"keys": [{"key", "retiredAt"?, "leakedFrom"?, "revokedAt"?}, …]}`, every key it has had. `linkhash.core.vault.vault_key_history()` reads it. Give each key once, or it raises `ValueError`.
- **Every countersignature on a receipt must be one of theirs,** the one it names in `keyFingerprint` where it names one. With `anchors=`, so must every countersignature on an anchor. `Report.witnessed` counts the receipts under anchors a vault countersigned, and `Report.countersigned` the settled receipts that still carry the settled countersignature.
- **A retired key's countersignature checks only when a policy service's decision token dates it** before the retirement. That token is checked against `policy_service_keys=`. An approval is dated by its decision's token's `iat`, and a settled countersignature by the receipt's latest such token.
- **Nothing else dates it.** Not the countersignature's own `at`, and not anything the agent's key signed, such as a local decision's token or an anchor's `closedAt`.
- **With nothing to date it,** the countersignature isn't counted and fails nothing, since it could be removed anyway and a routine key rotation must leave honest chains whole. `Report.uncounted` lists it: `[{"of": receiptId or anchorId, "type": "vault.settled" | "vault.approved" | "vault.anchored", "reason"}]`.
- **One dated after the retirement fails.** A leaked key's countersignature counts only before its `leakedFrom` (or its retirement, if earlier), and a revoked key's never.

**On every receipt.**

- Each `failed` or `policy_blocked` outcome's `retryAction` and `retryable` are its code's, by POV's table ([`pov-registry.json`](../specs/pov-registry.json)).
- Each decision token, whatever key issued it, lasts (`exp - iat`) no longer than 300 s, and was issued no later than 10 s after the payment was sent (`iat ≤ railSubmittedAt + 10 s`), and for the first decision no later than 10 s after its `policyAt`. It checks with 10 s of clock skew past its `exp`.
- Each `receiptId` is 1 to 128 characters from `!` to `~` (printable ASCII, no space), and no two receipts in one `verify()` call share one.
- Each amount is a strict decimal string, `[0-9]+(\.[0-9]+)?`: `"1"` or `"0.08"`, with no sign, exponent, space or underscore. `Money` refuses any other string.
- Each countersignature is of the type that belongs where it is: `vault.approved` on a decision, `vault.settled` beside a receipt, `vault.anchored` beside an anchor. `linkhash.core.vault.check_countersignature(…, kind=…)` checks one on its own.
- The receipts are read as strict JSON (`linkhash.core.parse.parse_strict`): UTF-8, no duplicate keys, and no `NaN` or `Infinity`.
- No token, by its `jti` or `decisionId`, is on two payments (two idempotency keys) among the receipts given.
- Every time is RFC 3339 with its offset, and a receipt at stage `submit` or `settle` says when it was sent (`railSubmittedAt`).
- It reads `prf/1.0` receipts ([PRF §5](../specs/provo-receipt-format.md#5-interoperability-statement)).

**What it returns.** A `Report` with `ok`, `count`, `chains`, `statuses`, `rail_checks`, `unsigned`, `assurance`, `anchors`, `anchored`, `unanchored`, `publications`, `published`, `unpublished`, `witnessed`, `countersigned`, `uncounted`, `error`, `broken_at`, `broken_input`, `starts`, `first` and `last`.

- `assurance` is how many receipts declare each tier (PRF §8.6). A receipt that declares none counts as `signed`.
- `broken_at` is the broken receipt's id, or `input N`. `broken_input` is where it is in what you gave, 1 for the first.

### `check_written()` in detail

- **The medium's namespace picks the reader.** `eip155`, any EVM chain by chain id and node URL, is the one it reads. Any other is reported as one this verifier can't read.
- **On EVM,** it checks each transaction there: in a block, from `publisher`, with the record's nonce, carrying its top hash and the one before. It also checks that the address has sent no transaction beyond those given, so none is withheld.
- **The records name one medium and one address.** `publisher` is the writer's address. Take it from somewhere the writer can't quietly change, never from the records.
- **It uses plain JSON-RPC,** no SDK.
- **It returns a `Written`:** `ok`, `error`, `unread`, `broken_at` (`publication N`), `count`, and `newest_at`, the newest one's block time. It never raises: a node that can't be read is an error in it, with `unread` true, since nothing is then known to be wrong.

### `provo pov-conformance` in detail

- **The mapping** is a function from one rail event to its POV outcome, given by import path. Each outcome must be one POV allows, and hold what its vector expects.
- **It prints** each vector that fails, and a count. It exits 0 when all pass, 1 when one fails, and 2 when the mapping or a file can't be read, or the mapping needs a package that isn't installed.
- **`--registry`** prints POV's registry.
- **The library's own mappings** are each rail's `pov_outcome`: `linkhash.provo.rails.x402:pov_outcome`, `….mpp:pov_outcome`, `….ucp:pov_outcome` (it needs `ucp-sdk`, as UCP's receipts do), `….acp:pov_outcome`, `….card.stripe:pov_outcome`.
- It also runs as `python -m linkhash.provo.conformance`.

### `provo verify` in detail

It runs every rail's own checks, as `verify()` does by default, and a file with no receipts fails.

- **It exits 1** when something is wrong, even if another check couldn't run. What stops it before the receipts are checked is different: a file or key it can't read, or a missing package that a payment channel's vouchers need. Then it exits 2.
- **It exits 2** when a check couldn't run: a file or key it can't read, a check whose package isn't installed, a node given to `--check-on-chain` that didn't answer about a receipt, or a publications' node that can't be read or wasn't given.
- **It exits 0** otherwise. A receipt on a network you gave no node for, or on a rail with no chain, is listed as not checked and doesn't change the exit code. Nor does a wallet whose transfers couldn't be listed, which the output names, unless one of its payments is still open: that list is the only check there is of it, so it exits 2.

Each option is one of `verify()`'s:

| Option | What it does |
|---|---|
| `--anchors FILE` | Checks the anchors (`anchors=`) |
| `--publications FILE` | Checks the publication records against the anchors (`publications=`) |
| `--publisher ADDRESS` with `--publications-node RPC_URL`, or `--check-on-chain MEDIUM=RPC_URL` | Checks that the publications were written to their medium (`check_written`) |
| `--mandate-issuer-keys FILE` | Checks the AP2 mandates |
| `--mandates FILE` | The mandates kept beside the receipts, one `{"receiptId", "mandate"}` per line |
| `--each` | `links=False` |
| `--vault-key` | `vaults=`: a key in hex, or a JSON file of a vault's key history |
| `--policy-service-key` | `policy_service_keys=`: a key as PEM, or a JSON file of the decision keys the engine publishes |
| `--unsigned-policy` | `unsigned_policies=` |
| `--allow-chains-ending-under-replaced-keys` | `chains_ending_under_replaced_keys=True` |
| `--one-chain-per-key`, `--continue-from` | As `verify()`'s |

`provo verify --help` explains every option.

### `Rails` in detail

- **Its sync clients:** `rails.x402`, `rails.ucp`, `rails.acp` and `rails.cards`.
- **What it was set up with:** `rails.agent_name`, `rails.principal`, `rails.personal`, `rails.signer`, `rails.vault`, `rails.connections`.
- **`rails.keyed_signer`:** the signer that holds every key these rails pay with, by name: `"receipt"`, `"x402:<network>"`, `"tempo:<chain id>"`. It holds the config's own keys, and reaches those the config names as `{"signer": "<ref>"}` through `setup(keyed_signer=…)`. `x402_signer()`, `tempo_account()` and `receipt_signer()` take it. A key you gave as `signer=` or `x402_signers=` isn't in it.
- **What it pays through:** `rails.list_rails()`, a `RailListing` for each rail (`rail`, `status`, `networks`, and `channels`, `transports` or `issuers` where the rail has them), `rails.batch_settlement` (`{network: scheme}`), and `rails.session(*, chain_id=None, **options)`, an MPP session.
- **Channels:** `rails.close_channel(id)` and `await rails.aclose_channel(id)` close a channel a payment named, and `rails.channels` is their store, a `ChannelStore` of `Channel` records.
- **`rails.resolve(receipt, prev_hash=…)`** closes an open receipt, except a payment channel's, for which it raises `ValueError` ([Open receipts: closing them](your-chain.md#open-receipts-closing-them)).
- **`rails.close()`** closes the clients it keeps and their connection pools. Or use `with provo.setup(…) as rails:`.

### `payment()` in detail

- **It yields `p`,** and sets `p.receipt` when it ends, or `None` if no payment was asked for.
- **One payment per block.** A second paid request in it, or a retry after a refusal, is stopped before signing: open a new block.
- **No block, no payment.** Where no block is open, an attached client doesn't pay. It raises `NoPaymentBlock`, or on x402 its SDK's `PaymentError`, and on cards a `RuntimeError`.
- **Who decides.** Each payment is decided before it is sent, and before it is signed except for a channel's deposit ([Where each rail decides](limits.md#where-each-rail-decides)), by the policy its client was attached with, and by a `mandate()` block open around it.
- **`mandate_ref`** is written to `intent.mandateRef` as given, unchecked, outside a `mandate()` block.
- **`purpose` and `principal`** are as `pay()` and `setup()` take them: a purpose, hashed plainly here unless `personal=` says otherwise, and an opaque id. The block's receipts carry them, and its attempt is number 1.
- **`personal`** is as `setup(personal=…)`, for this block. `provo.SaltedPersonal()` keeps the user's AP2 mandate beside its receipt ([Where the mandate goes](mandates.md#where-the-mandate-goes)).

## Pinned SDK versions

Provo reads each rail's SDK closely, so [Install](getting-started.md#install) pins each one to the version Provo is tested against. This is why:

| SDK | Pinned to | Why |
|---|---|---|
| x402 | 2.28.0, exactly | Provo labels the SDK's refusals by their wording ([What the receipt says](concepts.md#what-the-receipt-says)). A version that words one differently changes its receipt. A payment over your SDK cap is then `failed` · `validation_failed`, with no verdict, instead of `policy_blocked` · `policy_denied` with your cap as the reason. POV's advice for it becomes "fix the request" (`fix_request`) instead of "ask a person" (`escalate_human`). Nothing is paid either way, and the receipt still verifies. Only its label is wrong |
| pympp | 0.22.0, exactly | The same as x402. Provo labels pympp's refusals before paying by their wording: its `max_amount`, its allowlists, and a session's `max_deposit`. A refusal worded differently is `failed` · `validation_failed` (`refused by pympp`) |
| mcp | 2.3.0, exactly | `setup()` makes the MCP SDK's `Client` for a business's MCP endpoint, and UCP's MCP binding is tested on 2.3.0 |
| stripe | 17.0.0, exactly | Your Stripe client calls the API version its SDK names (for 17.0.0, `2026-10-28.endive`), and that version shapes the Issuing objects Provo reads. Stripe's shared payment tokens go through the same SDK. They use its `raw_request()` at the preview API version they need (`2026-09-30.preview`), since the SDK has no typed method for them yet |
| lithic | 0.135.0, exactly | Provo reads Lithic's cards and transactions, and Lithic's SDK is 0.x, so any release may change them |
| httpx | 0.28 or newer | A range, since many packages need httpx. Provo uses its client API, and the tests run on 0.28.1 |
| ucp-sdk | 0.5.0, exactly | Provo reads every UCP answer through its models ([UCP](rails/ucp.md)), for UCP 2026-08-25 |
| AP2 | a commit | AP2's SDK isn't on PyPI, where `ap2` is someone else's package ([Install](mandates.md#install)) |
| web3 | 7.16.0, by your own pin | It comes with x402's `evm` extra and pympp's `tempo` extra, and Provo reads EVM chains through it. Neither SDK pins it: with pympp it resolves to 7.16.0, which the whole suite and `provo-sdk-check` are tested with. x402 alone resolves to web3 8, which only the x402 install's tests cover. Add `pip install "web3==7.16.0"` to match the tested version exactly, as the quickstart does |

**A newer version of a pinned SDK** may label its receipts less exactly, as the table says, until Provo is tested against it. Wait for a Provo release that names it, or check it first with Provo's SDK checker ([Checking a newer SDK](#checking-a-newer-sdk)).

## Checking a newer SDK

`provo-sdk-check` checks whether newer versions of the payment SDKs still work with Provo. It is a package of its own, so that Provo itself stays small.

- **How it reads an SDK.** It reads each SDK installed in your environment without calling it. It imports their modules to read their classes.
- **What it checks.** It says whether everything Provo reads from the SDK is still there: the refusal wording in [Pinned SDK versions](#pinned-sdk-versions), the error classes, the fields, the statuses and the reason codes.
- **Which version to install.** Install it at your Provo's version, since it reads that release's own tables.

```bash
pip install linkhash-provo-sdk-check
provo-sdk-check                        # or only some: provo-sdk-check x402 stripe
```

With every SDK installed, extras included, at the versions Provo pins, it prints:

```text
Provo 0.1.1: the SDKs it reads, as installed here

x402 2.28.0: ok, 116 checks
pympp 0.22.0: ok, 78 checks
stripe 17.0.0: ok, 113 checks
lithic 0.135.0: ok, 164 checks
mcp 2.3.0: ok, 7 checks
ap2 0.1 (e1ea56db72a6): ok, 35 checks
ucp-sdk 0.5.0: ok, 73 checks
web3 7.16.0: ok, 20 checks

ACP has no SDK: Provo reads its checkouts as ACP 2026-04-17 defines them.
```

The number of checks for an SDK depends on the extras you installed. For SDKs newer than the ones Provo is tested with, it names the tested version and what to review. This is an illustration, with made-up version numbers:

```text
x402 2.29.0 (Provo is tested with 2.28.0): ok, 118 checks
  2 new value(s) Provo reads as its default, to review:
  - the errorReason "invalid_upto_evm_payload_recipient", in x402's ERR_ constants
    then: failed, counterparty_rejected at settle (settlement_unknown if its reply names a transaction): check it can't mean the money moved
  …
stripe 17.1.0 (Provo is tested with 17.0.0): ok, 113 checks
```

What each result means:

- **ok:** everything Provo reads is there, so Provo reads this version as it reads the tested one.
- **A change Provo can't read:** something it reads is gone or renamed, and the command exits 1. Keep the tested version until a Provo release reads the new one.
- **New values to review:** values this version declares that Provo doesn't know, and refusal wording its client didn't use before. Provo reads them as its default, and each says what Provo would record:
  - an unknown reason gets a generic code;
  - an unknown refusal is `failed` · `validation_failed`, and nothing was signed;
  - an unknown status after a payment was sent stays open (`settlement_unknown`).

`--strict` fails on new values too, for CI. `--json` prints the reports as JSON.

**What the servers send.** A server may send values its SDK doesn't declare. Stripe's test mode, for one, sends `authorization_controls`, which stripe-python doesn't list. When you ask, the checker reads these too, read-only and with test credentials only:

- **`--live provo.test.json`** reads your card issuers' test accounts. In Stripe's test mode, it reads the newest authorizations, disputes and cards. In Lithic's sandbox, it reads the newest transactions, disputes and cards. `--limit` sets how many of each, 100 by default.
  - It reports each label they sent that Provo doesn't know, never an amount, a merchant or a key.
  - The file is a config of its own in `provo.json`'s format. Only its card issuers are read: `stripe` with `stripe.issuing`, and `lithic`.
  - A Stripe key that isn't a test one (`sk_test_…` or `rk_test_…`), or Lithic set to anything but `"sandbox"`, is refused before any client is made. A restricted key that only reads Issuing will do.
- **`--ucp URL`** reads a UCP business's profile, which is public, for the UCP version it speaks.
- **x402, MPP and ACP** have no read-only way to see what their servers send. Only payments show it.

<!-- config:provo.test.json -->
```json
{
  "agent": {"name": "provo-sdk-check"},
  "stripe": {"secret_key": {"file": "keys/stripe-test.key"}, "issuing": {}},
  "lithic": {"api_key": {"env": "LITHIC_SANDBOX_KEY"}, "environment": "sandbox"}
}
```

**What it can't see:**

- A value that keeps its name but changes its meaning. Read the SDK's release notes for those.
- A label an account hasn't been sent yet.

ACP has no SDK, so Provo reads it as its spec defines it (ACP 2026-04-17). UCP is read through its SDK's models (`ucp-sdk`, for UCP 2026-08-25). The checker reads those like the other SDKs: each model and field Provo reads, and the checkout statuses and error codes they declare.
