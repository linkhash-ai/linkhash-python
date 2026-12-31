# linkhash-python

[![CI](https://github.com/linkhash-ai/linkhash-python/actions/workflows/ci.yml/badge.svg)](https://github.com/linkhash-ai/linkhash-python/actions/workflows/ci.yml)
[![PyPI: linkhash-provo](https://img.shields.io/pypi/v/linkhash-provo?label=linkhash-provo)](https://pypi.org/project/linkhash-provo/)
[![PyPI: linkhash](https://img.shields.io/pypi/v/linkhash?label=linkhash)](https://pypi.org/project/linkhash/)
[![Python versions](https://img.shields.io/pypi/pyversions/linkhash-provo)](https://pypi.org/project/linkhash-provo/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

**Provo: signed, linked receipts for AI agent payments. A free library from the dev team at [linkhash.ai](https://www.linkhash.ai/).**

```bash
pip install linkhash-provo
```

Provo is a Python library for teams whose AI agents spend money online.

It gives you the following:
- a standard interface for multiple payment rails, including x402, MPP, ACP, UCP, and virtual cards.
- the ability to set payment limits.
- tamper-evident payment receipts, signed with your key and linked to the receipt before it.
- the ability for anyone to check your agent payments with your public key.

At some point someone will ask what your agents paid, to whom, and under what limits. A log that the agent wrote itself will not be sufficient evidence, since it can be edited after the fact.

Provo gives each payment a receipt signed with your key and linked to the receipt before it. Anyone can check your receipts with just your public key, so a receipt that was edited, forged, or removed from before the newest shows.

**Status:** 0.1, alpha. The API may change.

[![Watch the video: signed receipts for AI agent payments, in 77 seconds](https://img.youtube.com/vi/Cn0EpYUkuSs/maxresdefault.jpg)](https://www.youtube.com/watch?v=Cn0EpYUkuSs)

*[Watch the video](https://www.youtube.com/watch?v=Cn0EpYUkuSs) (77 seconds, with captions): a quick tour. The payments in it are examples.*

## In a few lines

Pay, then verify. This runs in [`examples/quickstart/`](examples/quickstart) after its first run has made the keys. Its local seller asks for 0.01 USDC and settles nothing, so you need no wallet or funds:

```python
from linkhash import provo

import seller  # the quickstart's local x402 seller

# 1. Set your limits, and load x402 with your receipt key.
limits = provo.policy(
    policy_id="api-budget",
    max_per_tx={"USDC": "0.05"},
)
rails = provo.setup("provo.json", policy=limits)

# 2. Pay. The seller asks for 0.01 USDC on Base Sepolia.
p = provo.pay(
    seller.start(),
    rails=rails,
    idempotency_key="report-1",
    prev_hash=None,  # starts a new chain of receipts
)

# 3. Verify the receipts with your public key.
report = provo.verify(
    [r.to_dict() for r in p.receipts],
    [rails.signer.public_key()],
)

# The last receipt's status, and whether every check held.
print(p.receipts[-1].status, report.ok)
```

It prints `settled True`. From the command line, anyone with your public key can check a whole file of receipts. Change one amount in it, and the check fails at that receipt:

```text
$ provo verify receipts.jsonl --receipt-signer-key agent.pub
receipts file: receipts.jsonl
result:  BROKEN at rcpt_01a28625eab77e15a4d1a233150258f0 (line 1): hash mismatch
```

[Getting started](docs/getting-started.md) takes you from here to your own config in about five minutes.

## Supported rails

A rail is one way an agent can pay. `provo.pay()` is one call for all of them:

| Rail | What it is |
|---|---|
| **x402** | HTTP 402 payments. The seller answers `402 Payment Required` with its price, and the agent pays in a token, on-chain (EVM, Solana, TON) |
| **MPP** | The Machine Payments Protocol. The same 402 pattern, paid on the Tempo chain, as single charges or sessions |
| **ACP** | The Agentic Commerce Protocol. A merchant's checkout, paid with your payment provider's delegated token or a Stripe shared payment token |
| **UCP** | The Universal Commerce Protocol. A business's checkout, over REST or MCP |
| **Cards** | A virtual card the agent pays with, issued through Stripe Issuing or Lithic |

AP2, the Agent Payments Protocol, isn't a rail of its own: it carries the user's signed limits on what the agent may spend, and Provo checks them on the UCP checkouts that carry them.

## Packages

| PyPI | Import | What it is |
|---|---|---|
| [`linkhash-provo`](https://pypi.org/project/linkhash-provo/) | `from linkhash import provo` | Provo: the receipts, the rails, your spending limits, and the `provo` command. Start here |
| [`linkhash`](https://pypi.org/project/linkhash/) | `linkhash.core` | Signed records, each linked to the one before it. It knows nothing about payments, and Provo is built on it |
| [`linkhash-provo-sdk-check`](https://pypi.org/project/linkhash-provo-sdk-check/) | `provo_sdk_check` | The `provo-sdk-check` command. It checks whether newer versions of the payment SDKs still work with Provo |

```bash
pip install linkhash-provo    # brings linkhash; needs only cryptography
```

Python 3.12 or later. Each rail's SDK is installed separately, at the version Provo is tested against ([Install](docs/getting-started.md#install)). Note that `pip install provo` installs someone else's package.

## Open library and hosted services

The open library keeps your limits and your keys in the agent's process. That catches an honest mistake, but not an agent that misbehaves. LinkHash's hosted services, which are in early access, keep the decisions and the keys where the agent can't reach them. Everything in this library works without them. With access, moving to the policy engine and the vault takes their URL and an enrollment token from LinkHash, with nothing more to install: `provo.policy(url=…, enrollment_token=…, instance_key=…, instrument=…)` in place of your limits, and `provo.vault(url=…, policy=…, instrument=…)` for the payment keys.

- **The policy engine** decides every payment outside the agent, under one policy for a whole group of agents, and signs each decision. It can ask a person before a payment goes through.
- **The payments vault** holds the payment keys away from the agent and signs only what the engine approved. It countersigns each payment before it is sent, and again once settled where the rail lets it, and anyone can check its countersignatures.
- **The pay API** pays for a whole group of agents and keeps their receipts in one ledger. Agents call it through a client LinkHash provides with the service, which isn't part of this library.

The library speaks to the policy engine and the vault over an [open protocol](specs/linkhash-service-protocol.md). [With LinkHash's services](docs/services.md) compares the library with and without them. Checking receipts never needs the services. [Join the waitlist](https://www.linkhash.ai/#join) to ask for access.

## Documentation

- [The developer guide](docs/README.md): getting started, how it works, each rail, your chain, your limits, and production.
- [The specs](specs/): the receipt format (PRF), the outcome vocabulary (POV), linked records, the config schema, and the [LinkHash Service Protocol](specs/linkhash-service-protocol.md) the library speaks to LinkHash's policy engine and vault.
- [Changelog](CHANGELOG.md), [contributing](CONTRIBUTING.md), and [reporting a vulnerability](SECURITY.md).

## License

MIT. See [LICENSE](LICENSE).
