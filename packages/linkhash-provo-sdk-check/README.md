# linkhash-provo-sdk-check

[![PyPI](https://img.shields.io/pypi/v/linkhash-provo-sdk-check)](https://pypi.org/project/linkhash-provo-sdk-check/)
[![Python versions](https://img.shields.io/pypi/pyversions/linkhash-provo-sdk-check)](https://pypi.org/project/linkhash-provo-sdk-check/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/linkhash-ai/linkhash-python/blob/main/LICENSE)

Checks whether newer versions of the payment SDKs still work with [Provo](https://github.com/linkhash-ai/linkhash-python/blob/main/packages/linkhash-provo/README.md), the signed-receipt library for agent payments.

Provo turns what an SDK says into signed receipts. It reads a refusal's wording, an error's class, a field's name, a status and a reason code. A newer SDK that renames one of them would make a receipt say the wrong thing, and nothing would fail.

So Provo pins each SDK to the version it's tested with ([why each is pinned](https://github.com/linkhash-ai/linkhash-python/blob/main/docs/reference.md#pinned-sdk-versions)). When you want a newer one, this checker tells you whether Provo still reads it correctly, without waiting for a Provo release.

It's a package of its own so that Provo stays small. Install it only when you need it.

**Status:** 0.1, alpha. The API may change.

## Install and run

```bash
pip install linkhash-provo-sdk-check
provo-sdk-check                        # every SDK Provo reads that's installed here
provo-sdk-check x402 stripe            # only these
provo-sdk-check --live provo.test.json # also what your card issuers' test accounts sent (below)
provo-sdk-check --ucp https://shop.example   # also the UCP version a business speaks
```

Install it at the same version as your `linkhash-provo`, because it reads that release's own label tables. From Python:

<!-- example:sdk-check -->
```python
from provo_sdk_check import check

for report in check():
    if report.installed is None:
        continue  # an SDK you don't use
    print(report.sdk, report.installed, "ok" if report.ok else [f.what for f in report.broken])
```
<!-- /example:sdk-check -->

With every SDK at the version Provo pins, it prints:

<!-- output:sdk-check -->
```text
x402 2.28.0 ok
pympp 0.22.0 ok
stripe 17.0.0 ok
lithic 0.135.0 ok
mcp 2.3.0 ok
ap2 0.1 (e1ea56db72a6) ok
ucp-sdk 0.5.0 ok
web3 7.16.0 ok
```

## What it says

For SDKs newer than the ones Provo is tested with, it names the tested version and what to review. This is an illustration, with made-up version numbers:

```text
x402 2.29.0 (Provo is tested with 2.28.0): ok, 118 checks
  2 new value(s) Provo reads as its default, to review:
  - the errorReason "invalid_upto_evm_payload_recipient", in x402's ERR_ constants
    then: failed, counterparty_rejected at settle (settlement_unknown if its reply names a transaction): check it can't mean the money moved
  …
stripe 17.1.0 (Provo is tested with 17.0.0): ok, 113 checks
```

| Result | Means | Exit |
|---|---|---|
| ok | Everything Provo reads is there, so Provo reads this version as it reads the tested one | 0 |
| A change Provo can't read | Something Provo reads is gone or renamed. Each finding says what, where, and what Provo would do with it. Keep the tested version until a Provo release reads the new one | 1 |
| New values to review | Values this version declares that Provo doesn't know, and refusal wording its client didn't use before, read from its source. Provo reads them as its default, and each says what Provo would record. An unknown reason gets a generic code. An unknown refusal is `failed` · `validation_failed`, and nothing was signed. An unknown status after a payment was sent stays open (`settlement_unknown`) | 0, or 1 with `--strict` (for CI) |
| Not installed | You don't use that SDK | 0 |

`--json` prints the reports as JSON.

## What it checks

It reads each installed SDK without calling it: its source, its classes, and the values its typed objects declare. It imports the SDK's modules to read their classes, but no SDK's network code runs.

| SDK | What Provo reads from it, checked |
|---|---|
| every SDK | Each name Provo imports from it (read from the installed Provo's own source) |
| x402 | The wording of its client's refusals (and any it adds), its facilitators' error reasons (`ERR_` constants), its schemas' fields, its client's hooks, its token tables, its payment-identifier extension |
| pympp | The wording of its clients' refusals (and any they add), the error classes Provo tells apart and what they carry, its problem types, its challenges' fields |
| stripe | An authorization's statuses and decline reasons, a dispute's statuses, a card's limit intervals and statuses, the fields Provo reads, its error classes, its client's calls |
| lithic | A transaction's statuses, results and detailed results, a dispute's statuses, a card's states and the values Provo sends, the fields Provo reads, its error classes, its client's calls |
| mcp | A tool result's structured content and text |
| ucp-sdk | The models Provo reads a business's answers through |
| web3 | What Provo reads EVM chains with |
| ap2 | The limits a mandate can carry, against those Provo knows |

## Live checks: what the servers send

An SDK may not declare everything its server sends. Stripe's test mode, for one, still sends the decline reason `authorization_controls`, which stripe-python doesn't list. The live checks read what the servers actually sent, **read-only and with test credentials only**:

| Check | Reads | Needs |
|---|---|---|
| `--live CONFIG` | Stripe's test mode: the newest authorizations, disputes and cards. Lithic's sandbox: the newest transactions, disputes and cards. `--limit` of each, newest first (100 by default) | a config of test credentials, in `provo.json`'s format |
| `--ucp URL` | A UCP business's profile, at `/.well-known/ucp` on the URL's origin. It reads the UCP version the business speaks | Nothing, since a business's profile is public |

`CONFIG` is a file of its own, in the same format as `provo.json` ([its schema](https://github.com/linkhash-ai/linkhash-python/blob/main/specs/provo-config.schema.json)). Don't use the `provo.json` your agent pays with. Only its card issuers are read, so its other keys are never touched:

- `stripe`, with `stripe.issuing`, since a Stripe account without Issuing has no cards;
- `lithic`.

```json
{
  "agent": {"name": "provo-sdk-check"},
  "stripe": {"secret_key": {"file": "stripe-test.key"}, "issuing": {}},
  "lithic": {"api_key": {"env": "LITHIC_SANDBOX_KEY"}, "environment": "sandbox"}
}
```

Before it makes any client, the checker refuses:

- a Stripe key that isn't a test one (`sk_test_…` or `rk_test_…`);
- Lithic set to anything but `"sandbox"`;
- a Lithic `base_url` that is neither its sandbox, over https, nor this machine (`localhost`, `127.0.0.1`, `::1`, a `.localhost` or `.test` name), because Lithic tells sandbox from production by the address alone.

A Stripe restricted key that only reads Issuing will do.

It reports each label the servers sent that Provo doesn't know, with a count. It never reports an amount, a merchant, a card or a key. `--json` lists every label it read, known ones too, with how often. A live check that can't read, because of a refused key or no network, exits 1.

x402, MPP and ACP have no read-only way to see what their servers send. Only payments show it, so only Provo's own live tests see those, with test payments and test keys.

## What it can't see

- **A value that keeps its name but changes its meaning.** Read the SDK's release notes.
- **A label an account hasn't been sent yet.** A live check reads what happened. An account that never had a decline shows no decline reasons.
- **ACP checkouts.** ACP has no SDK. Provo reads it as its spec defines it (ACP 2026-04-17), and Provo's own tests check that.

UCP is read through its SDK's models (`ucp-sdk`), which this checks like the others. So is web3.py, through which Provo reads EVM chains. web3 comes with the x402 SDK's `evm` extra and with pympp's `tempo` extra:

- With pympp installed, it's web3 7. The checker compares with 7.16.0, the version CI tests on.
- With x402 alone, it's web3 8. Provo's install check (`scripts/test_installs.py`) runs the tests on web3 8 too. There the checker says `web3 8.0.0 (Provo is tested with 7.16.0)`, and checks everything Provo reads from it all the same.

## Development

The tests are in the repository only: the package on PyPI, wheel and source archive alike, doesn't carry them.
Clone [the repository](https://github.com/linkhash-ai/linkhash-python) to run them, with [uv](https://docs.astral.sh/uv/):

```bash
cd linkhash-python/packages/linkhash-provo-sdk-check
uv run pytest -q          # on the SDK versions Provo is tested with
uvx ruff check src tests
```

The tests use the library from the same checkout, [`packages/linkhash-provo`](https://github.com/linkhash-ai/linkhash-python/tree/main/packages/linkhash-provo). They check that the checker passes on the tested versions, catches each kind of change, and stays in step with the library's pins and tables.
