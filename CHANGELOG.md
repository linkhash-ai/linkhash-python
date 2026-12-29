# Changelog

All notable changes to the three distributions in this repository (`linkhash`, `linkhash-provo` and
`linkhash-provo-sdk-check`) are recorded here. They are released together, at one version, under one tag.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.1.1] - 2026-12-29

### Added

- **One `provo.pay()` call can try every rail.** With rails from `provo.setup()`, MPP and cards can be in the same list of
  options, and `provo.quote()` prices MPP too.
- **An error that ends a payment call carries the receipts made before it,** as `error.payment`.
- **Permit2.** An x402 offer paid by Permit2 says so in `offer.transferMethod`. On the `exact` scheme, a
  vault can sign or check such a payment; for a wallet the vault holds, set its network's `rpc_url`.
- **A node that didn't answer is told apart from something wrong:** in `unanswered` on `check_on_chain()`'s report, and
  `unread` on `check_written()`'s.

### Changed

- **`provo verify` exits 2 when a check couldn't run,** such as when a node doesn't answer about a payment. It
  exits 1 when something is wrong.
- **An ACP order the seller still has to approve** is `pending` with the reason `counterparty`, and counts toward your limits.
- **A vault's `is_remote` is now `signs_for_agent`.** `is_remote` still works, with a `DeprecationWarning`. A vault object of
  your own needs `signs_for_agent`.
- **An EVM wallet held by a vault, on a network with an `rpc_url`,** reuses the `batch-settlement` channel it left open. After
  a restart, call `remember_channel()` with the deposit's receipt first.
- **`provo.NoRailOffered`** no longer takes `hint`.

### Fixed

- **`provo.pay()` and `apay()`:** an ACP or UCP (REST) checkout whose last request never reached the seller is
  `failed`, not `settlement_unknown`, so its amount no longer counts toward your limits.
- **`setup()` and `attach()`** raise `TypeError` for a `vault=` they don't recognize. They used to ignore it.
- **`setup()` refuses an empty `x402.max_amount_per_payment`.** Each payment used to fail instead.
- **`verify()` and `check_on_chain()`** raise `ImportError` when a check needs a package that isn't installed. `verify()` used
  to call the receipts broken.
- **`check_anchors()`** refuses two anchors that cover the same record.
- **A statement record** whose `createdAt` isn't an RFC 3339 time doesn't verify.
- **`check_on_chain()`** lists the transfers of a wallet whose payment is still open, even when no payment from it settled.
  It no longer reports a channel deposit's transfer as one without a receipt.
- **A seller's price that can't be read,** such as one below zero, is refused before anything is signed on x402 and MPP.
- **A seller's answer that can't be read** leaves the payment `settlement_unknown`. It could end without a receipt.
- **A lost reply, or a request for nothing, on a payment channel** no longer makes `verify()` call the receipts after it broken.
- **An x402 seller's answer can't add fields to the receipt.** One could keep a payment out of a budget, or break the chain.
- **An ACP or UCP order completed in another currency** than the checkout's is recorded at the amount agreed, so your limits count it.
- **An MPP session's deposit,** refused once and retried, can't go to another payee than your policy decided on.
- **`resolve_channel()`** finds a first deposit whose reply was lost, when a later one went through.
- **`check_on_chain()`** reports a malformed receipt as unchecked. It used to raise.
- **`verify()`** refuses an amount that isn't a plain decimal (`1e3`, `+1`, `1_000`), wherever it is on the receipt.
- **`mpp.resolve()`** raises `ValueError` for a chain it has no node for. It used to return `None`, as for "not yet".
- **`rails.resolve()`** uses the config's `toncenter_api_key` for a TON wallet held by a vault.
- **`provo.pay()` and `apay()` on Solana and TON** reuse one connection to the network's node. Each payment used to open its own.
- **A connection to a node that answers with an HTTP error,** such as 429, is closed at once.
- **A card purchase of many charges** (seven or more on Lithic) can be resolved, and `verify()` catches any of its charges counted twice. The
  receipt's lists of charge and capture ids used to be cut at 256 characters. For a receipt already cut, `resolve()` and
  `money_back()` raise `ValueError`.
- **Refunds and disputes of a card purchase of several charges** are found on every charge, not only the last.
- **A card's charges, refunds and disputes** are read past the issuer's first 100.
- **An ACP cancel** the seller answers with a session that isn't canceled, such as one whose order was placed, is recorded as
  `failed`, not `cancelled`.
- **`check_on_chain()`** finds a TON payment the wallet made many other transfers after. After 50, it called the payment a
  mismatch.
- **Limits and totals are added exactly,** whatever decimal precision your program sets.
- **A Stripe token issued through a vault** expires with the payment's approval.
- **An MPP session paid with the agent's own key** works with `vault(countersign_url=…)`. Opening its channel was refused.
- **`cards.use()` of a vault's predefined card** works as the first thing a new process does. It used to raise.
- **A payment through an x402 channel that is refused before it is sent** is `failed`, not `settlement_unknown`.
- **An x402 channel paid with the agent's own key** works with `vault(countersign_url=…)`. Every payment after the first was
  refused.
- **With a remote vault,** a payment it signs without countersigning isn't sent.
- **A new MPP session** opens on the chain the seller names. It used the first Tempo chain in the config.
- **An AP2 payment mandate that names its checkout mandate** (`payment.reference`) can pay. Every payment under one was refused.
- **An idempotency key a header can't hold,** such as one with an accent, goes in the header as its hash, on ACP, UCP, Stripe and
  Lithic. An ACP checkout was sent with no key and could be completed twice; on the others, most such keys raised.
- **ACP requests** carry an `Idempotency-Key` on every `POST` and an `API-Version`, as ACP requires. Yours are kept.
- **An ACP credential step** names the session's payment handler (`handler_id`), as ACP requires, when it has only one that fits.
- **`ucp.tokenize()`** warns that it sends a card's details when the credential is a `pan`, not only a `card`.
- **`verify()`** refuses a receipt over 64 KiB, an `attempt.attemptNo` that isn't an integer from 1, and a `principal` that isn't
  an id of 1 to 200 printable characters without spaces.
- **`check_anchors()`** refuses two anchors that carry on from the same earlier one, when checking only what came since.
- **`resolve()` on x402 and MPP** raises `ValueError` for a receipt that records no amount. On x402, only once the chain shows the
  payment went through.
- **An ACP or UCP total below zero** is left off the receipt, and refused under a policy.
- **A Lithic refund** is counted on the purchase it belongs to.
- **`lithic.account_token` without `can_issue_cards`:** `setup()`'s error names the config's field.
- **The config schema** accepts what `setup()` accepts: `payer_key` may be left out for a wallet a vault holds, and
  `stripe.issuing.financial_account_id` needs `can_issue_cards: true`.

## [0.1.0] - 2026-12-18

The first release. The 0.0.1 uploads of `linkhash` and `linkhash-provo` on PyPI only reserved the names and
contain no code.

### Added

- **Linked records (`linkhash`).** Signed records, each linked to the one before it: RFC 8785 canonical JSON,
  Ed25519 signing with a local key or a signer of your own (a KMS, for example), and verification of a whole
  chain with only the public key. It knows nothing about payments and depends on `cryptography` alone.
- **Signed receipts for agent payments (`linkhash-provo`).** One receipt for every payment attempt, settled or
  not, signed with your key and linked to the receipt before it, in the open formats in `specs/` (PRF 1.0 and
  POV 1.0). Provo keeps no state: you keep the receipts.
- **Every rail through one call.** `provo.pay()` pays over x402 (EVM, Solana, TON), MPP (charges and sessions),
  ACP and UCP checkouts, and virtual cards issued through Stripe Issuing or Lithic, all set up from one
  `provo.json`. The user's AP2 mandates are checked on the UCP checkouts that carry them.
- **Your own limits.** `provo.policy()` caps each payment, each day and the total, and limits which merchants
  may be paid, on every rail. Nothing is signed over a limit, and each decision is recorded on the receipt.
- **Checking receipts.** `provo.verify()` and the `provo verify` command check a chain with only your public
  key, so an edited, forged, missing or reordered receipt shows. Every rail's own checks run by default, and no
  receipts at all is a failure, not a pass. `provo.load_public_key()` and `provo.public_key_pem()` read and write
  the public key as PEM. `provo.check_on_chain()` checks settled payments against the chain they were paid on, and
  `check_refunds` looks up refunds and disputes.
- **Anchors and publications.** An anchor covers the newest receipts with one signed hash, so receipts removed
  from the end of a chain show. A publication puts anchors on a public chain, so even the key's holder can't
  rewrite them unseen. Provo checks both.
- **What a receipt must be.** Each `receiptId` is 1 to 128 characters from `!` to `~`, unique within one
  `verify()` call. Each amount is a strict decimal string, `[0-9]+(\.[0-9]+)?`, and `Money` refuses any other.
  Receipts are read as strict JSON: `linkhash.core.parse.parse_strict` refuses duplicate keys, `NaN` and
  `Infinity`.
- **Decision tokens bound to their payment.** A token lasts no longer than 300 s (`exp - iat`), whatever key
  issued it, and is issued no later than 10 s after the payment was sent (`iat ≤ railSubmittedAt + 10 s`).
- **Key histories.** A receipt key can be replaced, and a vault's or a policy service's key retired or marked as
  leaked, without breaking what it signed before. A chain whose newest receipt is under a replaced key fails by
  default, since the old key's holder could have started it after the change; a chain known to have ended
  before passes with `chains_ending_under_replaced_keys=True` (the command's
  `--allow-chains-ending-under-replaced-keys`). A vault's countersignature must be of the type that belongs
  where it is; `check_countersignature(kind=…)` checks one on its own.
- **The SDK checker (`linkhash-provo-sdk-check`).** The `provo-sdk-check` command checks whether newer versions
  of the payment SDKs still work with Provo, before you upgrade past the versions Provo is tested with.
- **Open library, hosted services by address.** Everything above works with nothing hosted. LinkHash's policy
  engine and payments vault are reached by their address alone, with nothing more to install:
  `policy(url=…, enrollment_token=…, instance_key=…, instrument=…)` and `vault(url=…, policy=…, instrument=…)`, or
  `vault(countersign_url=…, policy=…)` for an agent that keeps its own payment keys. The engine decides each payment and
  signs its decision; the vault holds the payment keys and countersigns each payment. The protocol between the
  library and the services is open (`specs/linkhash-service-protocol.md`), and its client is in the core library:
  `linkhash.core.services` holds an agent's instance at the engine for code that holds it itself; its key may be in a
  store of yours, such as a KMS (`InstanceKeys`, also taken by `policy(url=…, instance_key=…)`). Checking receipts,
  a vault's countersignatures included, never needs the services.
- **API conventions.** Options are keyword-only after a call's first arguments. Each public module lists its
  names in `__all__`; a module or name that starts with an underscore is internal and may change in any release.

[0.1.1]: https://github.com/linkhash-ai/linkhash-python/releases/tag/v0.1.1
[0.1.0]: https://github.com/linkhash-ai/linkhash-python/releases/tag/v0.1.0
