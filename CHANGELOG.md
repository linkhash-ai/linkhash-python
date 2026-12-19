# Changelog

All notable changes to the three distributions in this repository (`linkhash`, `linkhash-provo` and
`linkhash-provo-sdk-check`) are recorded here. They are released together, at one version, under one tag.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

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

[0.1.0]: https://github.com/linkhash-ai/linkhash-python/releases/tag/v0.1.0
