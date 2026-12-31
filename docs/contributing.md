# Contributing

This page is for working on Provo itself. It covers the tests, the testnet wallets the live tests use, releasing, and where everything is in the repository.

Work from a clone of the repository:

```bash
git clone https://github.com/linkhash-ai/linkhash-python.git
```

The packages on PyPI carry only what installs and builds. Neither the wheel nor the source archive (the `.tar.gz`) has `tests/` or `scripts/`, and everything below uses them.

## Tests

`scripts/check.sh` runs CI's checks on one system and one Python, from the repository's root, with the same tools at the same versions:

- lint and format
- the workflows
- types
- secrets
- known vulnerabilities in the dependencies
- every package's tests, each with its coverage floor
- the quickstart

```bash
scripts/check.sh            # everything: about four minutes on a recent laptop
scripts/check.sh --fast     # lint, format, the workflows, secrets and types; no vulnerability scan, tests or quickstart: under a minute
```

Each package is tested from its own folder, with its own locked dependencies. The repository's own tests run from the root. They check the shared namespace, that no package reaches into another's private modules, the docstrings, that CI runs every partial install, the release scripts and the tools' pins.

```bash
(cd packages/linkhash && uv run --locked pytest -q)                   # the core
(cd packages/linkhash-provo && uv run --locked --group x402 --group rails --group ap2 pytest -q)   # Provo, every rail's SDK
(cd packages/linkhash-provo-sdk-check && uv run --locked pytest -q)   # the SDK checker, on the SDKs Provo is tested with
uv run --locked --project packages/linkhash-provo pytest -q tests     # the repository's own
```

CI also runs:

- the core's tests, and Provo's unit tests with every rail's SDK, on macOS and Windows;
- Provo's tests once per install (`scripts/test_installs.py`, below), each install a job of its own;
- two builds of the distributions, which must be byte-identical (`scripts/build.sh`);
- the core's and Provo's unit tests on the lowest dependency versions they allow, on Python 3.12 (`uv run --isolated --resolution lowest-direct pytest -q`);
- the quickstart in its own folder, from its own lock file.

The rest of this section is about Provo. Every command below runs from `packages/linkhash-provo`, and every path that starts with `tests/` or `scripts/` is under it.

```bash
cd packages/linkhash-provo
uv run --locked pytest -q                   # offline, with no rail's SDK: the tests that need one skip
uv run --locked --group x402 pytest -q      # plus the x402 tests, on requests and httpx, against a stub seller (still offline)
uv run --locked --group x402 --group rails --group ap2 pytest -q   # every rail's SDK and AP2's too: the whole suite, offline
uv run --locked python scripts/test_installs.py                    # once per install: none, each rail's SDKs alone, some together
```

### Partial installs

A developer installs only the SDKs of the rails they use, so the suite must run on any combination of them:

- A test file that needs an SDK throughout skips at its top, with `pytest.importorskip` before any import that needs it.
- A test, or a parametrized case, that needs an SDK its file doesn't is marked `needs(...)` (from `tests/support/sdks.py`).

`scripts/test_installs.py` checks this. Each install is a fresh environment, kept under `.installs/`, with the library, pytest and that install's SDKs at the pinned versions. An install passes when no test fails or errors there and its rails' own tests ran.

### The guide's examples

The examples in this guide are tested too, in `tests/integration/guide/`. Each one is copied into its own file and run with `python`, in order, in an empty folder with test keys. The only changes are the URLs, pointed at local stand-ins, each SDK's through its own setting. The network setups run up to the point where they would pay.

| Test file | What it runs |
|---|---|
| `test_guide.py` | Getting started's, x402's and the topic pages' examples, against the stub x402 seller |
| `test_guide_mpp.py`, `test_guide_acp.py`, `test_guide_ucp.py`, `test_guide_cards.py`, `test_guide_mandates.py` | One rail's page each, against stand-ins for that rail: an MPP seller and a Tempo node, an ACP merchant, a UCP business, Stripe's and Lithic's APIs |
| `test_guide_rails.py` | The examples that pay on several rails at once |
| `test_guide_channels.py` | The payment channels page, with x402's SDK and pympp alone |
| `test_guide_production.py` | In production's remote signer |
| `test_guide_policy_engine.py` | Your own limits' policy engine examples, against a stand-in policy engine that speaks [the protocol](../specs/linkhash-service-protocol.md) |

Each rail's stand-ins load only that rail's SDK. So `scripts/test_installs.py` proves each rail's page on that rail's install alone.

Every example is run by some test (`tests/project/test_guide_examples_run.py`), and the README's copies of examples are the guide's.

A config or a call is tested when an example runs with it. No test here checks the pages' links, or what the text around the examples says. When you change something the guide or the specs name, search them for it.

### Live tests, on testnets and in test modes

The live tests use real test tokens. Stripe's and Lithic's test modes move no money. Each file is named for its rail:

```bash
PROVO_LIVE_TESTNET=1 uv run --group x402 --group rails pytest tests/integration/live -v -s              # every rail
PROVO_LIVE_TESTNET=1 uv run --group x402 --group rails pytest tests/integration/live/test_mpp_*.py -v -s  # one rail's
```

When to run them:

- After a change to a rail, run that rail's live tests. For UCP or ACP, run `test_stripe_tokens.py` too.
- After a change to what every rail shares, run all of them.
- When pympp's pin moves, rerun `tests/unit/rails/mpp/test_mpp_push.py`. It runs pympp's own broadcast against a stand-in node. A push refusal counts as spent only because pympp hands over a transfer once it succeeded.

A test without its keys skips, so check that nothing you meant to run was skipped. Without `PROVO_LIVE_TESTNET=1`, every live test skips, and without the wallet file, the x402 and MPP ones do.

What each live test covers:

- **`tests/integration/live/test_x402_public.py`** pays on Base Sepolia (EIP-3009 and Permit2) and Solana devnet through the public x402.org facilitator, each through requests and through httpx. It also loses three replies on purpose and resolves them from the chain:
  - an EIP-3009 payment;
  - a Solana payment, found by the payer's signature;
  - an `upto` payment on Base Sepolia that settles less than was signed, with the amount read from the chain.

  All the receipts form one chain, verified at the end. It spends a small amount of test USDC.
- **The public facilitator sometimes fails to broadcast.** Its own wallet's transactions clash, or its node refuses the transaction ("Missing or invalid parameters"). Nothing settles then, and the receipt is `failed` with `rail_unavailable`. The live tests' seller settles the same payload again, up to three times, unless the answer names a transaction, which may have gone out.
- **`tests/integration/live/test_card_stripe.py`** (Stripe Issuing, test mode) and **`tests/integration/live/test_card_lithic.py`** (Lithic's sandbox) play each way a card payment can end, with the issuer's own test tools, in one verified chain. Then each looks up a refund (`money_back`).
  - Lithic's endings: cleared for less than authorized, declined over the limit, authorized then cleared, voided, and never charged.
  - Each also checks that `cards.issue` is idempotent, with a card of its own that it closes.
  - Lithic's also checks a card under a conditional rule that declines every merchant but one. That card goes first. Charged elsewhere, it is declined, and the next card pays.
  - Keys, and the cards they reuse: `$PROVO_STRIPE_TEST_KEY_FILE` and `$PROVO_LITHIC_SANDBOX_KEY_FILE` ([Setting up testnets and keys](testnets.md#what-the-live-tests-read)).
- **`tests/integration/live/test_x402_batch.py`** runs a batch-settlement channel on Base Sepolia, settled by x402.org, against a seller built on the SDK's own resource server. It makes a deposit, three requests by voucher and the cooperative refund. Then `resolve_channel` reads the claim and the refund from the contract. One verified chain. It spends a small amount of test USDC.
- **`tests/integration/live/test_mpp_charge.py`** makes plain MPP payments on Tempo's Moderato testnet, through `provo.apay`, against pympp's own charge server. One settles. One reply is lost on purpose after the transfer and resolved from the chain. One verified chain. Two more tests pay in push mode, where the payer broadcasts the transfer. The faucet tops the payer up when it runs low. It uses test pathUSD.
- **`tests/integration/live/test_mpp_session.py`** runs an MPP session on Tempo's Moderato testnet against pympp's own session server, whose account the testnet's faucet funds. It makes a deposit, requests by voucher, the seller's settlement midway and the close. Then `resolve_session` reads the escrow. One verified chain. It uses test pathUSD.
- **`tests/integration/live/test_ucp_checkout.py`** and **`tests/integration/live/test_acp_checkout.py`** pay checkouts through `provo.pay` with real Stripe shared payment tokens, in test mode. The business is the library's stand-in. At complete, it charges the token it is paid with, from a seller's sandbox.
  - A checkout within its token settles.
  - A checkout whose token you capped below its total is refused by Stripe and recorded as `limit_exceeded`.
  - One verified chain each.
- **`tests/integration/live/test_stripe_tokens.py`** sends the token request Provo sends, to Stripe's own API. It checks Stripe's rules ([ACP](rails/acp.md)):
  - the same request and key get the same token back, which a retry relies on;
  - a charge over the token's limit is refused and leaves the token usable;
  - one charge uses the token up.
- **`tests/integration/live/test_x402_ton.py`** pays on TON through requests and httpx, and resolves a lost reply from the chain.
- **`tests/integration/live/test_x402_mezo.py`** pays an 18-decimal token over $10 through Permit2, and resolves a lost reply, on the `exact` and `upto` schemes.

The TON and Mezo tests run the SDK's own facilitator locally, for tests only, because the public one doesn't settle them.

## Adding a rail

[Adding a rail](adding-a-rail.md) says what a new rail is made of, every place its name is added, the tests it is merged with, and the documents that change with it.

## The clients of the hosted services

`policy(url=…)` and `vault(url=…)` are clients of a hosted policy engine and a hosted vault, which are in early access ([join the waitlist](https://www.linkhash.ai/#join)), over [the service protocol](../specs/linkhash-service-protocol.md). They have one rule:

- **A client may** put a request together, sign it, send it, pass on the answer and verify it.
- **A client never** decides a payment, copies a service's rules or limits, or explains how a service checks a request. That is the service's own.

A service checks everything itself, whatever the client did. A change that adds a request to a client says so in its pull request, and changes the protocol with it.

## Releasing

The three distributions are released together, at one version, by a tag on a commit of `main`.

- **`develop`** is the default branch. Every change is merged there by a pull request, Dependabot's included.
- **`main`** holds released code only. It has no commits of its own: a release moves it forward to a commit of `develop`. Nothing is merged or squashed into it, so the two never drift apart.

### Set up once

These are set in the repository's settings on GitHub and on PyPI:

1. **Rulesets for the two branches.** `develop`, the default branch, takes pull requests only, squashed, with an approval and every check of CI passed. `main` can't be deleted or force-pushed, takes only a commit that passed every check of CI, and is moved by the maintainers only.
2. **A tag ruleset for `v*` tags.** Under Settings, Rules, Rulesets, add a tag ruleset that targets `v*`. Restrict creation, update and deletion to the maintainers, so nobody else can push a release tag.
3. **The `pypi` environment.** Under Settings, Environments, add an environment named `pypi`:
   - under Deployment branches and tags, allow only tags matching `v*`, so only a release tag can publish;
   - under Required reviewers, add at least one maintainer, who approves each upload.
4. **A trusted publisher on PyPI for each distribution.** For `linkhash`, `linkhash-provo` and `linkhash-provo-sdk-check`, add a publisher that names this repository, the workflow file `release.yml` and the environment `pypi`. A project not yet on PyPI gets a pending publisher, set up the same way. No PyPI token is kept anywhere. Remove any publisher that names another workflow file (an earlier `publish.yml`): PyPI trusts each one it lists.

### Each release

1. Set the version in each `packages/*/pyproject.toml`, and the pins on each other. `linkhash-provo` pins `linkhash==<version>`, and `linkhash-provo-sdk-check` pins `linkhash-provo==<version>`. Then run `uv lock` in each package's folder and in `examples/quickstart`: CI installs from the lock files.
2. In `CHANGELOG.md`, turn `## [<version>] - Unreleased` into the release's date, `## [<version>] - YYYY-MM-DD`. Add its link line at the bottom.
3. Run `python scripts/release_version.py v<version>`. It says whether the versions, the pins and the changelog agree. Merge the change to `develop`, and wait for CI to pass on it there.
4. Move `main` forward to that commit: `git push origin <commit>:main`. GitHub refuses it if a check hasn't passed, or if `main` would lose a commit.
5. Tag the commit `v<version>` and push the tag. The Release workflow (`.github/workflows/release.yml`) then:
   1. checks that the tag's commit is on `main`, and that the tag, the versions, the pins and the changelog agree, in seconds;
   2. runs every check of CI;
   3. builds the distributions and checks them with twine;
   4. waits for a reviewer's approval in the `pypi` environment;
   5. publishes them to PyPI.

**The builds are reproducible.** `scripts/build.sh dist` builds what a release publishes. `build-constraints.txt` pins the build backend, hatchling, and what it needs, to exact versions and hashes, and `SOURCE_DATE_EPOCH` is set to the commit's time. The build runs on Python 3.13, as CI and the release run it, whatever Python you have (uv fetches it). Two builds of the same commit are byte-identical (CI builds twice and compares), so anyone can rebuild a release and compare it with PyPI's files.

If something goes wrong:

- A tag that fails a check publishes nothing. Fix it, delete the tag, and tag again.
- If publishing stops partway, with one distribution uploaded, say, wait a few minutes, then rerun the workflow. PyPI can take that long to list a file it just took, and a file it doesn't list yet is uploaded again and refused. Before uploading, the workflow compares the SHA-256 of each file PyPI already has for this version with the one just built. Identical files are skipped. A file that differs stops the release, so one version never mixes files from two builds.
- A version on PyPI can't be uploaded again, even after it is deleted there. A fix is a new version.

## Maintainers

These are for the repository's maintainers.

**A local package index.** `scripts/local_index.py` (in `packages/linkhash-provo`) builds the three packages as users get them, serves them from a local PyPI on `127.0.0.1`, and waits. Anything that installs them by name, another project or a fresh environment, can then install a change that isn't released yet. Nothing leaves the machine:

```bash
cd packages/linkhash-provo
uv run python scripts/local_index.py --port 8765          # Ctrl-C stops it
uv pip install --index-url https://pypi.org/simple --extra-index-url http://127.0.0.1:8765/simple \
    --index-strategy first-index linkhash-provo==<version>
```

The local index is checked first, so a package of the same name on PyPI is never picked instead.

**The live tests, on the package as users get it.** `scripts/live_from_local_index.py` builds the packages, serves them from a local index, installs `linkhash-provo` by name into a fresh environment, and runs the live tests there ([Live tests](#live-tests-on-testnets-and-in-test-modes)):

```bash
uv run python scripts/live_from_local_index.py      # every rail
```

**Tracked files only.** This repository holds the files git tracks and nothing else. What git ignores, such as `.venv/`, `.installs/`, a `.mypy_cache/` or coverage data, stays on your machine: commit what the repository should carry.

## Repository layout

| Path | What |
|---|---|
| `specs/` | The specifications |
| `docs/` | This guide: its map (`README.md`), a page per topic, and `rails/`, a page per rail |
| `packages/linkhash/` | The core (`linkhash.core`): signed, linked records of any type, anchors and publications, with nothing about payments in it |
| `packages/linkhash-provo/` | The library, its tests, and the testnet setup scripts |
| `packages/linkhash-provo-sdk-check/` | The SDK checker (`linkhash-provo-sdk-check`, command `provo-sdk-check`): whether an installed SDK still has everything Provo reads from it |
| `examples/quickstart/` | The Quickstart ([Getting started](getting-started.md)): a first receipt against a local seller that fakes settlement |
| `examples/published/` | One chain's receipts, anchors and publication records, made up, to check yourself ([Publications](your-chain.md#publications-so-nobody-you-included-can-rewrite-it)) |
| `scripts/`, `tests/` | What checks, builds and releases the packages together, and its tests |
| `LICENSE` | MIT License |
