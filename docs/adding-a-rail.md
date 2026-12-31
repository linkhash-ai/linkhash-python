# Adding a rail

This page is for adding a payment rail to Provo: what you write, what tests come with it, and what a pull request
needs before it is merged. The five rails here are built this way, with small differences named below. Read [Contributing](contributing.md) first, for
how the tests are run.

Paths that start with `_internal/` or `spec/` are under `packages/linkhash-provo/src/linkhash/provo/`. Paths that start
with `tests/` or `scripts/` are under `packages/linkhash-provo/`. `specs/` and `docs/` are at the repository's root.

**Open an issue before you start.** Say which rail, which SDK or API it is paid through, and which of the three kinds
below it is. A rail that fits none of them needs a change to how `pay()` works, and that is agreed first.

## What a rail is here

A rail is a package, `rails/<rail>/`. There is no base class and no registry to subclass: the library finds a
rail by its name, in the `Rail` enum (`spec/names.py`) and by importing `linkhash.provo.rails.<rail>`. So the
folder's name, the enum's value and the `rail` written in every receipt are the same lowercase word.

Every rail does the same four things, with the rail's own SDK or client doing the paying:

1. **It hooks the client**, so the payment is seen where it is made (`attach()`).
2. **It asks the policies before anything is signed or sent**, at the most the payment can charge. (A payment
   channel's deposit may be signed first, by the SDK. It is decided before it is sent.)
3. **It maps how the rail said the payment ended** to one outcome from the
   [outcome vocabulary](../specs/provo-outcome-vocabulary.md).
4. **It writes one signed receipt** for the payment, linked to the one before.

`pay()` knows three kinds of rail. A new rail is one of them:

| Kind | How the seller is paid | The rails of this kind | Start from |
|---|---|---|---|
| A URL rail | The seller answers a request with HTTP 402 and its price; the agent pays and asks again | x402, MPP | `rails/mpp/` |
| A checkout | A merchant's checkout is opened, given a payment credential, and completed | ACP, UCP | `rails/acp/` |
| A card | A card the agent holds is charged, and its issuer says how it ended | card (Stripe Issuing, Lithic) | `rails/card/` |

A new card issuer is not a new rail. It is a package beside `rails/card/stripe/` that implements the `Issuer`
protocol (`rails/card/_issuer.py`) and is named in `rails/card/_issuers.py`. The tests, the SDK
checks and the documents below are still needed for it.

## The rail's package

ACP is the smallest whole rail, and the one to read beside this list. Its files, and what each must do:

| File | What it holds | Needed |
|---|---|---|
| `__init__.py` | The rail's public names, and nothing else. It imports no SDK | Always |
| `_common.py` | `RAIL`, the rail's name. `RAIL_DETAIL_KEYS`, the only keys of `railDetail` that are signed. `DEBUG_DETAIL_KEYS`, what goes to the log instead. The rail's own statuses and codes, as tables | Always |
| `_attach.py` | `attach(signer, client, *, policy, max_amount_per_payment=None)`: hooks the client, asks the policies, and records what was sent and answered | Always |
| `_outcome.py` | The rail's statuses and errors, mapped to an `Outcome`; and the receipt's offer | Always |
| `_receipt.py` | The receipt for a payment block, built with `block_receipt` (`_internal/block/_receipts.py`) | Always |
| `_checks.py` | `<Rail>Checks(RailChecks)`: what `verify` checks in this rail's receipts. It imports no SDK | Always |
| `_conformance.py` | `pov_outcome(event)`: one rail event in, its outcome out, for the conformance vectors | Always |
| `_resolve.py` | `resolve()`, and `aresolve()` too for a checkout: asks the rail how an open receipt ended, and never pays again | Always |
| `_quote.py` | `quote()` and `aquote()`: the price, before paying. `pay()` finds them by these names | For a URL rail or a checkout |
| `_money_back.py` | `money_back()`: refunds and reversals of a receipt's payment | If the rail can say |
| `_credential.py` | The step that gets the payment credential a checkout is completed with | For a checkout |

For cards, `_attach.py` is in each issuer's package (`rails/card/stripe/`, `rails/card/lithic/`), and `_conformance.py` in Stripe's.

What `attach()` must do, in every rail:

- **Refuse to pay outside a payment block** (`NoPaymentBlock`), and refuse a second payment in one block
  (`OnePaymentPerBlock`). x402's SDK raises its own `PaymentError` for both, and a card outside a block a
  `RuntimeError`.
- **Ask the policies before the payment is signed or sent**, through the block's own steps in `_internal/block/`,
  with the rail, the payee, the offer, the instrument and the most the payment can charge. A refusal ends the payment
  with a `policy_blocked` receipt and nothing sent.
- **Apply the rail's own cap** where it has one: the checkout and card rails take `max_amount_per_payment`
  (`_internal/_caps.py`), since nothing else bounds what a checkout charges.
- **Send the block's idempotency key** wherever the rail takes one, so a retry is the same payment.
- **Write one receipt however it ends**: paid, refused, failed, or not known yet. A payment whose end isn't known is
  an open receipt, which `resolve()` closes later.

What must hold for the whole package:

- **No SDK is imported when the package is imported.** A developer installs only the SDKs of the rails they use, and
  `provo verify` reads every rail's receipts with none installed. (Only a payment channel's vouchers need one, to
  check their signatures.) Import the SDK inside the functions that use it, or
  under `TYPE_CHECKING`.
- **Only the keys in `RAIL_DETAIL_KEYS` are signed**, each value at most 256 characters (except a list of ids named in
  `id_lists`, which is kept whole), and none of them a secret, a
  token or a person's details. The keys in `DEBUG_DETAIL_KEYS` go to the log (`rails/_logged.py`), and the receipt names
  them in `logged`. Any other key is dropped, and named in `dropped`.
- **Sync and async are both there**, or the pages below say which is missing and why (MPP is async only; cards are
  sync only).
- **The types check**: `uvx pyright` passes in `packages/linkhash-provo`, with the rail's SDK installed.

## Where the rail's name is added

The library names its rails in these places. `grep` for an existing rail's name to find each branch.

| Where | What is added |
|---|---|
| `spec/names.py` | The `Rail` enum's member. `attach()` fails without it |
| `_internal/config/` | The rail's section of the config. Its name goes in `_TOP` and `KNOWN`, and in `RAILS` for a URL rail or `CHECKOUTS` for a checkout. The keys it takes go in `_fields.py`, and the record it's read into in `_records.py`. The function that reads it gets a file of its own, such as `_x402.py` |
| `specs/provo-config.schema.json` | The same section, the same keys. A test holds the two equal |
| `_internal/setting_up/` | `setup()` reads the section and makes the client; `Rails` holds it, closes it, lists it in `list_rails()` and sends `resolve()` to it |
| `_internal/_options.py` and `__init__.py` | For a checkout or a card: the option a caller names it by in `pay(..., options=[...])`, exported from `linkhash.provo` |
| `_internal/picking/` and `_internal/paying/` | How `pay()` picks the rail: read from a seller's 402 (a URL rail), or from the caller's options |
| `_internal/_discover.py` | How `discover()` learns that a site takes the rail, if a site can say |
| `_internal/_capabilities.py` | The rail's row: whether it quotes, resolves, reports money back, settles on-chain, and which clients it has |
| `_internal/_caps.py` | The cap for one payment that the checkouts and cards share, with its one default |
| `_internal/_money_back.py` | `check_refunds()` sends the rail's receipts to its `money_back()`, if it has one |
| `_internal/_onchain.py` | For a rail that settles on-chain: where the transfer is read from the receipt |
| `_internal/vault/` | For a rail that pays through LinkHash's hosted vault, which is in early access ([join the waitlist](https://www.linkhash.ai/#join)): the signer its SDK takes, which asks the vault to sign, in a module of its own such as `_wallets.py` or `_tempo.py`, and the kind of key `vault()` names for it in `_vault.py`. The vault's side is in [the protocol](../specs/linkhash-service-protocol.md#146-per-rail) |
| `_internal/_install.py` | The SDK's pinned version, and the message that says how to install it |
| `spec/_rail_checks.py` | `every_rail_checks()` lists the rail's `<Rail>Checks()`, which `verify()` and `provo verify` run by default. Without it the rail's own checks are skipped, and nothing says so |

## Outcomes

A rail never invents an outcome. Each of its statuses and errors maps to a status, a stage and, when it failed, an
error code from the vocabulary (`spec/outcome.py`, `spec/error_codes.py`). A code used at a stage the vocabulary
doesn't allow fails when the receipt is built.

- **What the rail doesn't define falls to the vocabulary's defaults**, in section 10 of the
  [outcome vocabulary](../specs/provo-outcome-vocabulary.md). A refusal by the SDK before anything is sent is
  `validation_failed`. A status the rail doesn't define, after sending, is `settlement_unknown`, never `settled`.
- **Money that may have moved is never reported as not moved.** When the rail can't say, the receipt is open.
- **The mapping is a table**, in `_common.py` for a checkout, in `_outcome.py` for x402 and MPP, and in each issuer's
  `_issuer.py` for cards, so the SDK checker and the conformance vectors read the same one.

The rail ships its conformance vectors:

- `specs/pov-vectors/<rail>.json`: one vector for each row of the rail's mapping, an event as the rail gives it and
  the outcome expected. `specs/pov-vectors/acp.json` shows the shape.
- A mapping table for the rail in section 10 of the outcome vocabulary, or a sentence saying which table it follows.
- Its entry in `tests/unit/core/test_conformance.py`.

```bash
uv run provo pov-conformance linkhash.provo.rails.<rail>:pov_outcome ../../specs/pov-vectors/<rail>.json
```

## The rail's SDK

- **The pin.** The SDK's version goes in two places:
  - a dependency group in `packages/linkhash-provo/pyproject.toml`, which is `rails` unless the SDK needs a group of
    its own;
  - `PINS` in `_internal/_install.py`.

  The library has no extras. A developer installs the SDK themselves, and the message that tells them how comes from
  `_install.py`.
- **The install lines** in [Getting started](getting-started.md) and in `packages/linkhash-provo/README.md`, and the
  table of [pinned SDK versions](reference.md#pinned-sdk-versions).
- **The SDK checker.** `packages/linkhash-provo-sdk-check` says whether an installed SDK still has everything Provo
  reads from it. To add the SDK:
  1. Add a module for it, listing each class, field and refusal the rail reads, as a table.
     `src/provo_sdk_check/_mpp.py` shows one.
  2. Add it to `SDKS`.
  3. Pin the same version in that package's `sdks` group.
  4. Add its row to that package's README.

  A rail with no SDK, read from a published specification, names the specification's version in `SPECS` instead.

## Tests

A rail is merged with all of these. Every command runs from `packages/linkhash-provo`.

| Tests | Where | What they must show |
|---|---|---|
| The rail's own, offline | `tests/unit/rails/<rail>/` | Payments that settle, that the rail refuses, that fail, and whose end isn't known, each with the receipt it writes. A policy's refusal, with nothing sent. The rail's cap, if it has one. A retry with the same idempotency key. A second payment in one block, refused. `quote()`, `resolve()` and `money_back()`, where the rail has them. Sync and async |
| Every status and error | `tests/unit/rails/<rail>/` | Each row of the rail's mapping gives the outcome the vocabulary says, and a status the rail doesn't define gives the default |
| What is signed | `tests/unit/rails/<rail>/` | `railDetail` holds only `RAIL_DETAIL_KEYS`; `DEBUG_DETAIL_KEYS` are logged, and the rest is dropped, by name |
| The rail's checks | `tests/unit/rails/<rail>/` and `tests/unit/rails/test_one_chain.py` | `<Rail>Checks` passes the rail's own receipts and fails one whose `railDetail` disagrees with its offer. A chain with every rail's receipts verifies |
| Conformance | `tests/unit/core/test_conformance.py` | The rail's vectors pass |
| With the other rails | `tests/unit/rails/` (`test_setup*.py`, `test_pick.py`, `test_pay_options.py`, `test_rail_caps.py`, `test_money_back.py`, and `test_checkout_pay.py` for a checkout) | The rail is set up from a config, picked by `pay()`, capped, and its refunds reported, as the others are |
| Its name | `tests/unit/core/test_names.py` | The `Rail` enum lists it |
| Partial installs | `scripts/test_installs.py` | With the rail's SDK alone installed, its tests run and don't skip. With the SDK absent, everything else still passes and `provo verify` still reads its receipts |
| Live | `tests/integration/live/test_<rail>_*.py` | A real payment on the rail's testnet or test mode: it settles, the receipt verifies, `resolve()` reads it back, and for an on-chain rail the transfer is found on its chain. It runs only with `PROVO_LIVE_TESTNET=1` |
| The guide's examples | `tests/integration/guide/test_guide_<rail>.py` | Every example on the rail's page runs, against a stand-in |
| The SDK checker | `packages/linkhash-provo-sdk-check/tests/` | The pinned SDK reads clean, and the checker's version equals the library's pin |

How the tests are written:

- **Through the public API.** A unit test calls what a developer calls. It may fake an HTTP transport, an
  environment variable, the working directory, or a missing SDK, and nothing else. An integration test fakes nothing.
  `tests/project/test_test_rules.py` enforces this.
- **Against a stand-in for the other side.** The seller, merchant or issuer is a small local server in
  `tests/support/` that answers as the real one does (`tests/support/acp_merchant.py` is ACP's), registered in
  `tests/support/guide_stand_ins.py` for the guide's examples.
- **Skipped cleanly without the SDK.** A file that needs the SDK throughout starts with `pytest.importorskip`. A
  single test uses `needs(...)` from `tests/support/sdks.py`, where the SDK's module is added to `GROUPS`.
- **A change comes with a test that fails without it.**

```bash
uv run --group x402 --group rails --group ap2 pytest -q    # the whole suite, offline
uv run python scripts/test_installs.py                     # each rail's SDKs alone, and none
PROVO_LIVE_TESTNET=1 uv run --group x402 --group rails pytest tests/integration/live/test_<rail>_*.py -v -s
uvx pyright                                                # the types
uvx ruff check . && uvx ruff format --check .              # from the repository's root
```

**The live tests need what only you may have:** a funded testnet wallet, or the rail's test-mode key.

- Say in the pull request what they ran against, and paste their output. A maintainer runs them again before merging.
- Add what the rail needs to [Testnets](testnets.md): the wallet, the faucet, the test-mode account.
- Name each live file in [Contributing](contributing.md). A test checks that every live file is named there.

A rail with no testnet and no test mode can't be tested live, and isn't merged.

## Documents

| Document | What is added |
|---|---|
| `docs/rails/<rail>.md` | The rail's page, with the sections ACP's has: Install; Pay with `pay()`; From a config; The building block; What the receipt records; Outcomes; Quote, cancel and resolve; What to know; Testing against the rail. Every example on it is tested |
| `docs/rails/README.md` | Its row in each table: the rails, how a rail is picked, sync and async, who is paid, and the capabilities |
| `docs/README.md` and `README.md` | The rail in the list of rails |
| `docs/every-rail.md` | Its section of the config that sets up every rail |
| `docs/reference.md` | Its config fields, its option, its building blocks, and its SDK's row in the pinned versions |
| `docs/your-chain.md` | Its row in each table: where the idempotency key goes, how an open receipt is closed, the networks checked on-chain, and money back |
| `docs/limits.md` | Its row in where each rail asks the policies |
| `docs/getting-started.md` | The install line |
| `docs/testnets.md` | What its live tests need |
| `specs/provo-vocabulary.md` | The rail in the definition of a rail, and its own words in the table of terms |
| `specs/provo-outcome-vocabulary.md` | Its mapping table, and its vectors' file in the list |
| `CHANGELOG.md` | One line, under the next version |

The receipt format itself doesn't change for a new rail. `rail` is the rail's name, and `railDetail` is the rail's
own. A rail that needs a new field on every receipt is a change to the format, and a separate proposal.

## Before you open the pull request

- [ ] The rail's package has every file marked Always, and imports no SDK when it is imported.
- [ ] The policies are asked before anything is signed or sent, and a refusal sends nothing.
- [ ] Every status and error the rail defines has a row in its mapping, a vector, and a test.
- [ ] `railDetail` signs only the listed keys, and no secret, token or personal detail.
- [ ] `provo verify` runs the rail's checks, with no SDK installed (but for a payment channel's vouchers).
- [ ] The whole suite passes offline, `scripts/test_installs.py` passes, and the lint and the types are clean.
- [ ] The live tests ran, and their output is in the pull request.
- [ ] The SDK checker knows the SDK, at the same pinned version.
- [ ] The rail's page is written, every table that lists the rails has its row, and the changelog has its line.
