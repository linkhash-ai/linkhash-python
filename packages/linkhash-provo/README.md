# Provo

[![CI](https://github.com/linkhash-ai/linkhash-python/actions/workflows/ci.yml/badge.svg)](https://github.com/linkhash-ai/linkhash-python/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/linkhash-provo)](https://pypi.org/project/linkhash-provo/)
[![Python versions](https://img.shields.io/pypi/pyversions/linkhash-provo)](https://pypi.org/project/linkhash-provo/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/linkhash-ai/linkhash-python/blob/main/LICENSE)

Signed, linked receipts for agent payments.

AI agents now pay on their own: for API calls, checkouts and cards. Provo gives each payment a receipt signed with your key and linked to the receipt before it. Anyone can check your receipts with only your public key, so a receipt that was edited, forged, or removed from before the newest shows.

**It keeps nothing.** You keep the receipts, and pass the newest one's hash to the next payment.

**Status:** 0.1, alpha. The API may change.

## What it does

- **One call for every rail.** A rail is one way an agent can pay. `provo.pay()` pays a 402 seller (x402, MPP), a checkout (ACP, UCP), a card at any merchant, or a payment channel. The user's AP2 mandates go to the same call, `mandates=`.
- **One config.** `provo.setup("provo.json", policy=limits)` sets up every rail from one file, under your limits. Pass `provo.NO_POLICY` to pay with none. The config names where each key is, never the key ([Getting started](https://github.com/linkhash-ai/linkhash-python/blob/main/docs/getting-started.md)).
- **Every attempt is a receipt.** Settled, failed, refused before signing, or unknown when a reply is lost. A refusal can come from your policy or from your x402 client's spend controls. A seller that can't be reached when it is first asked is no payment: there is no receipt, and `p.error` says why.
- **Tamper-evident.** Each receipt's hash covers the previous receipt's hash. An edit, a forgery, a fork, or a receipt missing from before the newest (the first one too) shows.
- **Open formats.** Receipts use the outcome terms of [POV 1.0](https://github.com/linkhash-ai/linkhash-python/blob/main/specs/provo-outcome-vocabulary.md) and the receipt format [PRF 1.0](https://github.com/linkhash-ai/linkhash-python/blob/main/specs/provo-receipt-format.md), both specified in the repository.
- **Your x402 client, unchanged.** Provo attaches to the official SDK's hooks, on requests or httpx (async), on EVM, Solana and TON. It never holds the payment key of a client you attach. `provo.setup()` does read a key your config names, and signs with it in your process.
- **Lost replies resolved from the chain** on EVM, Solana and TON, never by paying again.
- **Payment channels, a receipt per money movement.** x402's batch settlement (EVM) and MPP's sessions get a receipt for the deposit, each request paid from it, each settlement, and what comes back, read from the chain ([batch settlement](https://github.com/linkhash-ai/linkhash-python/blob/main/docs/rails/x402.md#batch-settlement-a-payment-channel-a-receipt-per-money-movement)).
- **Checked against the chain.** `check_on_chain` asks each network whether the transaction a settled receipt names moved what it says, and lists transfers no receipt names. `check_refunds` looks up refunds and disputes, read-only: on cards, UCP orders, and the ACP orders you pass it. x402 and MPP expose none ([checking receipts](https://github.com/linkhash-ai/linkhash-python/blob/main/docs/your-chain.md#checking-receipts), [refunds](https://github.com/linkhash-ai/linkhash-python/blob/main/docs/your-chain.md#money-that-came-back-refunds-and-disputes)).
- **Your own limits, on every rail.** A `policy()` caps each payment, each day and in all, and which merchants, each limit in one currency. Give it once, where your rails are set up or attached. Over a limit, nothing is paid. Its decisions, and a token for each allow, are on the receipt ([your own limits](https://github.com/linkhash-ai/linkhash-python/blob/main/docs/limits.md)).
- **The user's AP2 mandates, on the UCP checkouts that carry them.** AP2, the Agent Payments Protocol, carries the user's signed limits on what the agent may spend. Provo checks them after your policy, in the checkout's currency, with past spend counted from your receipts. Everywhere else your policy decides alone ([AP2 mandates](https://github.com/linkhash-ai/linkhash-python/blob/main/docs/mandates.md)).
- **Built on [`linkhash`](https://github.com/linkhash-ai/linkhash-python/tree/main/packages/linkhash).** The linking, hashing and signing underneath are a package of their own, with nothing about payments in it. A receipt is one type of linked record ([Linked records](https://github.com/linkhash-ai/linkhash-python/blob/main/specs/linkhash-linked-records.md)).

**Open library or hosted services.** This library keeps your limits and your keys in the agent's process. LinkHash's hosted policy engine and payments vault, which aren't open yet, keep the decisions and the keys where the agent can't reach them: the engine signs each decision and can ask a person first, and the vault holds the payment keys and countersigns each payment. Once they open, moving to them takes their URL and an enrollment token from LinkHash, with nothing more to install: `policy(url=…, enrollment_token=…, instance_key=…, instrument=…)` and `vault(url=…, policy=…, instrument=…)` ([With LinkHash's services](https://github.com/linkhash-ai/linkhash-python/blob/main/docs/services.md)). Checking receipts never needs them. [Join the waitlist](https://www.linkhash.ai/#join) and we'll notify you when they're ready.

## Install

```bash
pip install linkhash-provo    # from linkhash import provo; it brings `linkhash`, and needs only `cryptography`
```

Python 3.12 or later.

Then the SDK of each rail you use, at the version Provo is tested against ([why each one is pinned](https://github.com/linkhash-ai/linkhash-python/blob/main/docs/reference.md#pinned-sdk-versions)):

<!-- install:rails -->
```bash
pip install "x402[httpx,requests,evm,extensions]==2.28.0"   # x402 on EVM; add svm (Solana), tvm (TON)
pip install "pympp[tempo]==0.22.0"         # MPP on Tempo: charges and sessions
pip install "httpx>=0.28"                  # ACP, and UCP over REST: Provo makes their calls through your httpx client
pip install "ucp-sdk==0.5.0"               # UCP: its official SDK's models, which Provo reads every answer through
pip install "mcp==2.3.0"                   # UCP over MCP
pip install "stripe==17.0.0"               # cards through Stripe Issuing, and Stripe's tokens for ACP and UCP
pip install "lithic==0.135.0"              # cards through Lithic
pip install "ap2 @ git+https://github.com/google-agentic-commerce/AP2@e1ea56db72a6385bce3e5c1112b3a56ce60acb43"   # AP2 mandates: not on PyPI
```
<!-- /install:rails -->

Want a newer SDK than the one Provo is tested with? `provo-sdk-check` checks whether newer versions of the payment SDKs still work with Provo. It's a package of its own: `pip install linkhash-provo-sdk-check` ([how it works](https://github.com/linkhash-ai/linkhash-python/blob/main/docs/reference.md#checking-a-newer-sdk)).

## Quick start

**A first receipt in 5 minutes, with no wallet.** Clone the repository, then run `uv run python first_receipt.py` in [`examples/quickstart/`](https://github.com/linkhash-ai/linkhash-python/tree/main/examples/quickstart). It pays a local seller that fakes settlement. Then `uv run provo verify receipts.jsonl --receipt-signer-key agent.pub` checks the result ([the guide's Quickstart](https://github.com/linkhash-ai/linkhash-python/blob/main/docs/getting-started.md#quickstart-in-5-minutes)).

In your own program, the rails you use are set up from one config, `provo.json`. No key is written in it, and [its schema](https://github.com/linkhash-ai/linkhash-python/blob/main/specs/provo-config.schema.json) lets your editor check it. Here it sets up x402 on Base Sepolia. [Every rail's config](https://github.com/linkhash-ai/linkhash-python/blob/main/docs/every-rail.md#every-rails-config) adds the others to the same file:

<!-- config:provo.json -->
```json
{
  "agent": {"name": "data-agent", "receipt_signing_key": "keys/agent.seed"},
  "x402": {
    "max_amount_per_payment": "$1",
    "networks": [{"network": "eip155:84532", "payer_key": "keys/evm.key"}]
  }
}
```

The config names where each key is, never the key. A key can be in:

- a file, such as `keys/evm.key`, read from the config file's folder and readable by you alone;
- a field of a JSON file;
- an environment variable, `{"env": "EVM_PRIVATE_KEY"}`. A file's path can come from one too, so a config you commit names none of your paths.

Before you run it, put your payer's key in `keys/evm.key`. `setup()` names any key it can't find, never the key itself. Make the receipt key once, readable by you alone:

```bash
(umask 077 && mkdir -p keys && python -c "from linkhash.provo import LocalSigner; print(LocalSigner.generate().seed().hex())" > keys/agent.seed)
```

Then, in your program, two payments, the second linked to the first. Replace `https://api.example.com/data` with a seller of yours that answers 402. The payer needs test USDC on Base Sepolia ([Testing on a testnet](https://github.com/linkhash-ai/linkhash-python/blob/main/docs/rails/x402.md#testing-on-a-testnet)):

<!-- example:basics-setup -->
```python
import json
from pathlib import Path

from linkhash import provo

rails = provo.setup("provo.json", policy=provo.NO_POLICY)  # every rail it sets up, with one receipt key: here, x402
print([r["rail"] for r in rails.list_rails() if r["status"] == "configured"])

saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []

def keep(p):  # every receipt the call made, in order, paid or not
    for r in p.receipts:
        receipts.append(r.to_dict())
        with saved.open("a") as f:
            f.write(json.dumps(receipts[-1]) + "\n")

def this_payment():  # its own idempotency key, linked to the newest receipt (the agent's name: the config's)
    return {
        "idempotency_key": f"data-{len(receipts) + 1}",
        "prev_hash": receipts[-1]["receiptHash"] if receipts else None,
    }

for _ in range(2):
    keep(provo.pay("https://api.example.com/data", rails=rails, **this_payment()))
print([(r["railDetail"]["rail"], r["outcome"]["status"]) for r in receipts])
print(receipts[1]["prevReceiptHash"] == receipts[0]["receiptHash"])  # the second links to the first
```
<!-- /example:basics-setup -->

It prints `['x402']`, then `[('x402', 'settled'), ('x402', 'settled')]` and `True`. Keep the receipt key. A new one each run signs receipts nobody can check against the old ones.

Next:

- [Getting started](https://github.com/linkhash-ai/linkhash-python/blob/main/docs/getting-started.md) has the rest: a quote before paying, your limits as a parameter, and keeping your receipts.
- Checkouts, cards and payment channels go through the same call, each on its rail's page ([the rails](https://github.com/linkhash-ai/linkhash-python/blob/main/docs/rails/README.md)).
- [Every rail at once](https://github.com/linkhash-ai/linkhash-python/blob/main/docs/every-rail.md) pays for a trip on all five rails under one budget.
- The [full chain pattern](https://github.com/linkhash-ai/linkhash-python/blob/main/docs/your-chain.md#managing-your-chain) saves each receipt even when the SDK refuses.

**Check receipts** with only the public key, `agent.pub` (the guide shows how to write it):

<!-- example:verify -->
```python
from linkhash.provo import load_public_key, verify

with open("receipts.jsonl") as f:
    receipts = f.read().splitlines()                  # JSON lines, or dicts; any order

report = verify(receipts, [load_public_key("agent.pub")])   # each agent's key; one that was replaced: [[old, new]]
print(report.ok, report.count, report.chains, report.statuses, report.error, report.broken_at)
```
<!-- /example:verify -->

```bash
provo verify receipts.jsonl --receipt-signer-key agent.pub
```

**What's up to you.** Provo keeps no state, so these are yours:

- keeping every receipt;
- taking turns when payments run at once, or keeping a chain per instance;
- a fresh idempotency key for each payment, your own id that stays the same across its retries;
- resolving lost replies.

The guide lists each, with what catches a slip: [What Provo keeps, and what's yours](https://github.com/linkhash-ai/linkhash-python/blob/main/docs/concepts.md#what-provo-keeps-and-whats-yours).

## Development

The tests and the `scripts/` folder are in the repository only. The package on PyPI, wheel and source archive alike,
carries neither. Clone [the repository](https://github.com/linkhash-ai/linkhash-python) to run them.

```bash
cd linkhash-python/packages/linkhash-provo
uv sync
uv run pytest -q                       # offline; x402 tests skip
uv run --group x402 pytest -q          # plus the x402 tests (still offline)
uv run --group x402 --group rails --group ap2 pytest -q   # every rail's SDK and AP2's: the whole suite (still offline)
PROVO_LIVE_TESTNET=1 uv run --group x402 pytest tests/integration/live/test_x402_public.py -v -s   # real test-USDC payments
```

## License

MIT. See [LICENSE](https://github.com/linkhash-ai/linkhash-python/blob/main/packages/linkhash-provo/LICENSE).
