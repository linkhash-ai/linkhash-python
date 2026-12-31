# MPP (`linkhash.provo.rails.mpp`)

MPP, the Machine Payments Protocol, is HTTP's 402 pattern with a payment method the seller names. It works in three steps:

1. The seller answers `402` with a challenge in a `WWW-Authenticate: Payment` header.
2. Your client signs a credential for it and asks again.
3. The seller answers with the resource and a `Payment-Receipt`.

Provo pays through pympp, MPP's Python SDK, and watches each payment through pympp's own hooks. It hands back one signed receipt for each payment, linked to your previous one.

- **Use it when** a seller's 402 carries a `WWW-Authenticate: Payment` challenge. Pay each request on its own, which MPP calls a charge. Or pay many requests from one deposit, in a session, MPP's payment channel ([Sessions](#sessions-a-payment-channel-a-receipt-per-money-movement)).
- **It pays on Tempo,** a chain built for stablecoin payments, in its TIP-20 stablecoins (6 decimals). This page uses Tempo's testnet, Moderato (chain 42431), and its test stablecoin, pathUSD. pympp has other methods too, such as a Stripe one and EVM chains. Provo records their payments as well, but this page and its tests cover Tempo.
- **It's async underneath.** pympp has no sync client.
  - With the clients you attach, pay with `await provo.apay(…)` and quote with `await provo.aquote(…)`. `provo.pay()` turns an MPP client away.
  - With rails from `provo.setup()`, `provo.pay()` pays MPP too, as `apay()` does, and `provo.quote()` prices it.

**For MPP itself, its own docs are authoritative.** See [mpp.dev](https://mpp.dev), pympp's [repository](https://github.com/tempoxyz/pympp) for its Python SDK, and [Tempo's docs](https://docs.tempo.xyz) for Tempo. This page shows where Provo fits around pympp's calls. Its examples are one way to make those calls, so check them there.

## Install

Install Provo, and pympp with its Tempo extra, at the version Provo is tested against. [Pinned SDK versions](../reference.md#pinned-sdk-versions) says why it's pinned exactly. MPP needs no other rail's SDK:

```bash
pip install linkhash-provo            # Provo
pip install "pympp[tempo]==0.22.0"    # MPP on Tempo: charges and sessions
```

## Pay with `apay()`

Attach your pympp methods with your receipt key and your policy, then pay the URL.

- `attach(signer, methods, policy=…)` takes pympp's client methods and the policy that decides every payment through them. Here the method is one Tempo charge, with pympp's own cap per payment.
- It builds pympp's payment transport around them, and returns the `httpx.AsyncClient` that pays through it.
- `apay()` asks the seller, pays the challenge, and returns the payment, `p`, with its receipt.

Each example on this page is a whole program. It keeps its receipts in `receipts.jsonl`, links each new one to the last, and prints what it paid. Run them one after another and they make one chain.

<!-- example:rails-mpp-apay -->
```python
import asyncio
import json
import os
from pathlib import Path

from mpp.methods.tempo import TempoAccount
from mpp.methods.tempo import client as tempo

from linkhash import provo
from linkhash.provo.rails import mpp

PATH_USD = "0x20c0000000000000000000000000000000000000"  # Tempo's test stablecoin, 6 decimals
saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []
limits = provo.policy(policy_id="routes", max_per_tx={"pathUSD": "0.05"}, receipts=receipts)  # your own limit

account = TempoAccount.from_key(os.environ["TEMPO_PRIVATE_KEY"])
http = mpp.attach(
    provo.LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"])),
    [tempo.charge(account=account, chain_id=42431, currency=PATH_USD, max_amount="1", max_amount_decimals=6)],
    policy=limits,  # what decides every payment through this client
)  # pympp's own cap: at most 1 pathUSD per payment

p = asyncio.run(provo.apay(
    "https://optimizer.example/route",
    rails=[http],
    agent_name="trip-agent",
    idempotency_key=f"trip-{len(receipts) + 1}",
    prev_hash=receipts[-1]["receiptHash"] if receipts else None,
))
with saved.open("a") as f:
    f.write(json.dumps(p.receipt.to_dict()) + "\n")
print(p.rail, p.receipt.status, p.receipt.to_dict()["offer"]["amount"])
```
<!-- /example:rails-mpp-apay -->

It prints:

```text
mpp settled {'amount': '0.01', 'currency': 'pathUSD'}
```

What `apay()` takes, beside `rails=`:

- **`agent_name`, `idempotency_key`, `prev_hash`:** the same on every rail ([Pay on any rail](../getting-started.md#pay-on-any-rail)). The result is the `payment()` block. It has `p.receipt`, `p.response` (the seller's reply, a `provo.Reply`), `p.error` (what ended the request instead), `p.ok` and `p.rail`.
- **`policy=`, on `attach()`:** your own limits, each in one currency ([Your own limits](../limits.md)). The policy decides every payment through this client, before pympp signs anything.
  - It's required. Give `NO_POLICY` to pay with none, said outright.
  - A refusal raises `provo.PolicyBlocked`. Its `policy_blocked` receipt is on the error's payment, `e.payment.receipt`.
  - LinkHash's hosted policy engine, `provo.policy(url=…)`, is in early access ([join the waitlist](https://www.linkhash.ai/#join)). It is awaited, so the event loop isn't held while it decides.
- **`options="mpp"`:** pay only over MPP, whatever else the seller offers. With an MPP client alone, that's what happens anyway.
- **A user's AP2 mandate** (`mandates=`) doesn't decide MPP payments. MPP carries no mandate, so your policy decides alone ([Everywhere else, your policy decides](../mandates.md#everywhere-else-your-policy-decides)).

`apay()` asks the seller once, unpaid. It hands the 402 to pympp as the answer to pympp's own first request, so nothing is asked twice.

What happens when the seller can't be paid over MPP:

- **A seller that can't be reached** is no payment. Nothing is decided or signed, and there is no receipt. `p.error` says what ended it, `p.ok` is false, and `p.raise_for_status()` raises it.
- **A seller whose 402 doesn't name MPP** raises `provo.NoRailOffered` before anything is signed, with no receipt. Its `offered` says what the seller does take (`['x402']`). The message reads: `http://…/data asks for payment over x402; you gave: mpp (mpp: the merchant's 402 doesn't name it)`.
- **An MPP client passed to the sync `provo.pay()`** raises `TypeError`: `rails: the mpp client is async: use await provo.apay / provo.aquote`.

## From a config

`provo.setup()` makes the same client from a config. It builds pympp's Tempo method, with its key, chain, token, cap and RPC, and attaches it with your receipt key. Here is a config with MPP alone. The full config, with every rail in one, is in [The config: `provo.setup()`](../getting-started.md#the-config-provosetup).

<!-- config:mpp.json -->
```json
{
  "agent": {"name": "trip-agent", "receipt_signing_key": "keys/agent.seed"},
  "mpp": {
    "tempo": [
      {
        "chain_id": 42431,
        "payer_key": {"env": "TEMPO_PRIVATE_KEY"},
        "token_address": "0x20c0000000000000000000000000000000000000",
        "max_amount_per_payment": "1",
        "rpc_url": "https://rpc.moderato.tempo.xyz",
        "session": {"max_deposit": "1"}
      }
    ]
  }
}
```

- **`chain_id`:** Tempo's testnet, 42431 (mainnet is 4217).
- **`payer_key`:** the payer's Tempo private key, here from an environment variable. No key is ever written in the config. [The config: `provo.setup()`](../getting-started.md#the-config-provosetup) lists the ways to name one.
- **`token_address`:** the stablecoin it pays in, here pathUSD.
- **`max_amount_per_payment`:** pympp's own cap per payment, in the token.
- **`rpc_url`:** where pympp sends Tempo's transactions, and where `rails.resolve()` reads them. `resolve_session()` takes its own, as `config=MPPConfig(rpc={chain_id: url})`.
- **`session`:** limits for an MPP session made from this method ([Sessions](#sessions-a-payment-channel-a-receipt-per-money-movement)). `max_deposit` is what it may lock up in escrow. The optional `top_up_amount` is what each later deposit adds.

<!-- example:rails-mpp-setup -->
```python
import asyncio
import json
from pathlib import Path

from linkhash import provo

rails = provo.setup("mpp.json", policy=provo.NO_POLICY)  # pympp's Tempo method, attached with the config's receipt key
print([r["rail"] for r in rails.list_rails() if r["status"] == "configured"])

saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []

p = asyncio.run(provo.apay(  # the agent's name comes from the config
    "https://optimizer.example/route",
    rails=rails,
    idempotency_key=f"trip-{len(receipts) + 1}",
    prev_hash=receipts[-1]["receiptHash"] if receipts else None,
))
with saved.open("a") as f:
    f.write(json.dumps(p.receipt.to_dict()) + "\n")
print(p.rail, p.receipt.status)
```
<!-- /example:rails-mpp-setup -->

It prints:

```text
['mpp']
mpp settled
```

## The building block: a `payment()` block

`apay()` opens a `payment()` block around one request through the attached client. Open the block yourself when you send the request yourself. The client then pays inside your block, as it does inside `apay()`'s.

<!-- example:rails-mpp -->
```python
import asyncio
import json
import os
from pathlib import Path

from mpp.methods.tempo import TempoAccount
from mpp.methods.tempo import client as tempo

from linkhash.provo import NO_POLICY, LocalSigner, payment
from linkhash.provo.rails.mpp import attach

PATH_USD = "0x20c0000000000000000000000000000000000000"  # Tempo's test stablecoin, 6 decimals
account = TempoAccount.from_key(os.environ["TEMPO_PRIVATE_KEY"])
http = attach(
    LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"])),
    [tempo.charge(account=account, chain_id=42431, currency=PATH_USD, max_amount="1", max_amount_decimals=6)],
    policy=NO_POLICY,  # none here, said outright (Your own limits)
)  # pympp's own cap: at most 1 pathUSD per payment

saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []

async def main():
    with payment(
        agent_name="trip-agent",
        idempotency_key=f"trip-{len(receipts) + 1}",
        prev_hash=receipts[-1]["receiptHash"] if receipts else None,
    ) as p:
        await http.get("https://optimizer.example/route")
    return p

p = asyncio.run(main())
with saved.open("a") as f:
    f.write(json.dumps(p.receipt.to_dict()) + "\n")
print(p.receipt.to_dict()["railDetail"]["rail"], p.receipt.status)
```
<!-- /example:rails-mpp -->

It prints:

```text
mpp settled
```

- **The rules are every rail's** ([The rails](README.md)). One paid request per block, and no paying outside a block.
  - A second paid request in the block isn't paid (`OnePaymentPerBlock`).
  - A seller that asks again within the paid request gets no second payment. pympp returns its 402.
- **`attach()`'s options:**
  - `assets={address: (symbol, decimals)}`, for a token outside Provo's table. A challenge in a token whose decimals Provo doesn't know isn't paid.
  - `order_challenges` and `allowed_origins`, pympp's own, passed through.
  - `vault=`, what `provo.vault()` made, to have LinkHash's hosted vault, which is in early access ([join the waitlist](https://www.linkhash.ai/#join)), check each Tempo payment before pympp sends it.
  - Any other keyword goes to the `httpx.AsyncClient`, such as `timeout=60`. The transport's own keywords (`verify`, `cert`, `http2`, `limits`, `proxy`, …) go to the transport under pympp's.
  - Or give your own `transport=` to send through, with those settings on it. Passing both raises `TypeError`.
- **Connections from a config.** `provo.setup(…, connections=…)` gives each call's MPP client a transport that its `SellerConnections` lends, through `lent()`. Connections to sellers then stay open between calls. Without it, each call opens its own.
- **A session isn't attached.** `attach()` refuses pympp's session method and names the call to use instead ([Sessions](#sessions-a-payment-channel-a-receipt-per-money-movement)).

## The receipt's `railDetail`

Every MPP receipt says, in its `railDetail`, what the challenge asked and how it was paid. The common fields carry the amount, the counterparty and the reference ([What the receipt says](../concepts.md#what-the-receipt-says)). Here are the fields that say how the last example paid:

<!-- example:rails-mpp-detail -->
```python
import json
from pathlib import Path

receipt = json.loads(Path("receipts.jsonl").read_text().splitlines()[-1])  # the MPP payment above
for key in ("rail", "method", "intent", "mode", "chainId", "currency", "amountAtomic", "recipient", "payer"):
    print(f"{key}: {receipt['railDetail'][key]}")
```
<!-- /example:rails-mpp-detail -->

It prints:

```text
rail: mpp
method: tempo
intent: charge
mode: pull
chainId: 42431
currency: 0x20c0000000000000000000000000000000000000
amountAtomic: 10000
recipient: 0x742d35Cc6634c0532925a3b844bC9e7595F8fE00
payer: 0x19E7E376E7C213B7E7e7e46cc70A5dD086DAff2A
```

- **`mode`:** who broadcast Tempo's transfer.
  - `pull`: the payer signed a transaction and the seller broadcast it.
  - `push`: the payer broadcast it before asking, so the money moved before the seller answered ([Push mode: what to know](#push-mode-what-to-know)).
  - `proof`: a zero-amount challenge's proof, with no transfer.
- **`txHash`:** the transfer's hash, when pympp can derive it. `challengeId` and `realm` name the challenge.
- **`challengeFormat`:** `mpp`, or `x402` for an x402 offer pympp paid (below).
- **A session's receipts** add the channel: `channelId`, `sessionAction`, `escrow`, and a voucher's `cumulativeAmount` and `voucherSignature`.

## Outcomes

How each way a payment ends is recorded, in the terms of POV, the outcome vocabulary (`status` · `error.code`):

| What happened | Receipt |
|---|---|
| `200` with a `Payment-Receipt` | `settled`: the receipt's reference and the challenge's amount (Stripe-method payments stay reversible) |
| Your method's own caps refused it (`max_amount`, allowed chains or currencies, `allowed_origins`) | `policy_blocked`, with the reason as the verdict |
| No method pays the challenge | `failed` · `unsupported_capability`, in a block of your own. `pay()` and `apay()` pass MPP over instead, and raise `provo.NoRailOffered`, with no receipt, when no other option was tried |
| The token's decimals aren't known | the same, with `validation_failed`: nothing paid. Provo reads decimals from its own table and `assets=`, never from the challenge: pympp signs the raw amount whatever decimals a seller states, so a challenge that states other decimals than its token has isn't paid either |
| A price that can't be read, such as one below zero | the same, with `validation_failed`: nothing paid |
| A problem after paying (`verification-failed`, `payment-expired`, …, and a session's: `session/insufficient-balance`, `session/channel-finalized`, …), or a `403` | `failed`, mapped as in POV §10.2 (a problem type it doesn't know: `counterparty_rejected`, POV's default; `payment-outcome-unknown`: `settlement_unknown`). In Tempo's pull mode (`railDetail.mode: "pull"`) the seller broadcasts the transaction, so a seller that refuses the credential moved nothing. pympp's rule: its Tempo client pays in pull mode whenever the challenge allows it ("a local account prefers pull") |
| A `402` after paying that asks to be paid afresh, with a fresh challenge: no problem, `payment-required`, or `payment-action-required` (a 3-D Secure step, say) | `pending` · `payer_action`: `actionDescriptor` names the challenge (`{"type": "challenge", "url", "challengeId"}`) and `expiresAt` is its `expires` (POV §10.2's "402 + fresh Challenge"). Pay it, in a payment of its own. This one counts at its maximum, after it expires too. With no fresh challenge to pay, `payment-required` is `failed` · `credential_invalid` and `payment-action-required` `failed` · `unsupported_capability` |
| Any `4xx` after paying in Tempo's push mode (`railDetail.mode: "push"`) | `failed` · `credential_invalid`, though the money moved: pympp broadcast the transfer and saw it succeed before asking (it never hands over a transfer that reverted), and the seller refused the credential after it. The transfer is in `railDetail.txHash`. Don't pay again for it, and ask the seller for the money back: your policies keep counting it as spent ([What it counts: your receipts](../limits.md#what-it-counts-your-receipts)), and `provo ledger` counts it in what was spent |
| pympp's `PaymentOutcomeUnknownError` (a `5xx` or no reply after paying) | `settlement_unknown`, with the transaction hash when pympp can derive it: `resolve()` settles it later |

## Quote and resolve

**Quoting.** `await mpp.aquote(http, url)` asks the price without paying.

1. It sends the request unpaid.
2. It lets your methods choose the challenge they'd pay. Their own limits, such as `max_amount`, refuse one over a cap.
3. It stops before a credential is made.

It returns a `provo.Quote` and makes no receipt. A reply that asks for no payment makes the quote `free`. A `4xx` or `5xx` makes it `unavailable`.

<!-- example:rails-mpp-quote -->
```python
import asyncio
import os

from mpp.methods.tempo import TempoAccount
from mpp.methods.tempo import client as tempo

from linkhash.provo import NO_POLICY, LocalSigner
from linkhash.provo.rails import mpp

PATH_USD = "0x20c0000000000000000000000000000000000000"
account = TempoAccount.from_key(os.environ["TEMPO_PRIVATE_KEY"])
http = mpp.attach(
    LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"])),
    [tempo.charge(account=account, chain_id=42431, currency=PATH_USD, max_amount="1", max_amount_decimals=6)],
    policy=NO_POLICY,
)

q = asyncio.run(mpp.aquote(http, "https://optimizer.example/route"))  # nothing is signed
print(q.status, q.offer["amount"])
```
<!-- /example:rails-mpp-quote -->

It prints:

```text
offered {'amount': '0.01', 'currency': 'pathUSD'}
```

`await provo.aquote(url, rails=[http])` does the same through the one call. It quotes a seller whose 402 doesn't name MPP as `unsupported` (`unsupported_capability`). To read a 402 you already have, `provo.offered_rails(response)` lists the rails it names.

**Resolving.** `resolve(receipt, prev_hash=…, signer=…, config=MPPConfig(rpc={chain_id: url}))` asks the chain what happened to a `settlement_unknown` payment. If it can tell, it returns a new receipt that resolves the old one, through `railDetail.resolvesReceiptId`, linked after `prev_hash`. Otherwise it returns `None`. It never pays again.

- It can tell for a Tempo transaction whose hash is known: Tempo's public RPCs are the default (mainnet 4217, Moderato 42431).
- It can tell for an EIP-3009 authorization, an EVM payment pympp made. That path needs the x402 SDK, and an RPC of yours for its chain.
- The payer can't look up a Stripe-method payment.

## A seller that may speak x402 or MPP

When you pay on both rails and don't know which one a seller speaks, give `apay()` both clients. It reads the seller's 402 and pays over the first of your rails it names.

- A `PAYMENT-REQUIRED` header or an `x402Version` body is x402.
- A `WWW-Authenticate: Payment` challenge is MPP.

`rails` takes one client per rail, in your order of preference. This example needs both SDKs, x402's and pympp's ([x402](x402.md)):

<!-- example:rails-pick -->
```python
import asyncio
import json
import os
from pathlib import Path

from eth_account import Account
from mpp.methods.tempo import TempoAccount
from mpp.methods.tempo import client as tempo
from x402 import x402Client
from x402.mechanisms.evm.exact import register_exact_evm_client
from x402.mechanisms.evm.signers import EthAccountSigner

from linkhash.provo import NO_POLICY, LocalSigner, apay
from linkhash.provo.rails import mpp, x402

signer = LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"]))
evm = x402Client()
register_exact_evm_client(evm, EthAccountSigner(Account.from_key(os.environ["EVM_PRIVATE_KEY"])))
PATH_USD = "0x20c0000000000000000000000000000000000000"
account = TempoAccount.from_key(os.environ["TEMPO_PRIVATE_KEY"])
clients = [
    x402.attach(signer, evm, policy=NO_POLICY),  # tried first, when the seller offers both
    mpp.attach(
        signer,
        [tempo.charge(account=account, chain_id=42431, currency=PATH_USD, max_amount="1", max_amount_decimals=6)],
        policy=NO_POLICY,
    ),
]

saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []

p = asyncio.run(apay(
    "https://optimizer.example/route", rails=clients, agent_name="trip-agent", idempotency_key=f"trip-{len(receipts) + 1}", prev_hash=receipts[-1]["receiptHash"] if receipts else None))
with saved.open("a") as f:
    f.write(json.dumps(p.receipt.to_dict()) + "\n")
print(p.rail, p.receipt.status)
```
<!-- /example:rails-pick -->

This seller speaks MPP only, so x402, tried first, is passed over with no receipt. It prints:

```text
mpp settled
```

The sync pair, `provo.pay()` and `provo.quote()`, picks the same way among sync clients. Only x402 has a sync client, an `x402ClientSync`, so with sync clients it pays x402 alone:

<!-- example:rails-pick-sync -->
```python
import json
import os
from pathlib import Path

from eth_account import Account
from x402 import x402ClientSync
from x402.mechanisms.evm.exact import register_exact_evm_client
from x402.mechanisms.evm.signers import EthAccountSigner

from linkhash.provo import NO_POLICY, LocalSigner, pay
from linkhash.provo.rails import x402

signer = LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"]))
evm = x402ClientSync()
register_exact_evm_client(evm, EthAccountSigner(Account.from_key(os.environ["EVM_PRIVATE_KEY"])))

saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []

p = pay(
    "https://api.example.com/data", rails=[x402.attach(signer, evm, policy=NO_POLICY)], agent_name="trip-agent", idempotency_key=f"trip-{len(receipts) + 1}", prev_hash=receipts[-1]["receiptHash"] if receipts else None)
with saved.open("a") as f:
    f.write(json.dumps(p.receipt.to_dict()) + "\n")
print(p.rail, p.receipt.status)
```
<!-- /example:rails-pick-sync -->

It prints:

```text
x402 settled
```

`attach()` marks each client with its rail and whether it's sync. So the wrong kind is refused before anything is sent, with an error that names the call to use. From one config, `provo.setup()` makes both rails' clients ([The config: `provo.setup()`](../getting-started.md#the-config-provosetup)).

**x402 through pympp.** pympp also pays x402 offers, through its EVM method. Those receipts say so, in `railDetail.challengeFormat: "x402"`. For x402 itself, use `linkhash.provo.rails.x402` on the official x402 SDK ([x402](x402.md)).

## Push mode: what to know

These are pympp's rules (0.22.0), not Provo's, as its client and its own server behave on Tempo's testnet, Moderato. [pympp's repository](https://github.com/tempoxyz/pympp) is authoritative.

- **The money moves before the seller answers.** Push mode is `mode="push"` on Tempo's charge, or a challenge that offers only push. In push mode, pympp broadcasts the transfer itself, waits for it to succeed, then sends the seller its hash. Each receipt says which mode paid, in `railDetail.mode`.
- **A seller set up right can still refuse a push, after the transfer.** pympp's own server answers `402` with a fresh challenge in three cases:
  - The challenge ran out on the way. pympp's client signs only a challenge with at least 15 seconds left before it expires.
  - The route's request changed since it asked, such as a price that moves per request.
  - Its secret changed, through a restart that makes a new one or a rotation.

  It answers `403` when the hash was used already, or is bound to another challenge.
- **Nothing pays it again.** pympp's client takes a `402` after a push as final. The transfer's memo binds it to the one challenge, so it can't pay for another request, and the seller answers `403`. The seller has the money, and only the seller can give it back.
- **So read `railDetail.mode` before you take a failed MPP payment for nothing moved.** A push the seller refused is `failed` · `credential_invalid`, with its transfer in `railDetail.txHash`. `verify` with `MPPChecks()` flags a push-mode receipt that names its transfer but is failed for another reason. Such a receipt would give its hold back.

## Sessions: a payment channel, a receipt per money movement

An MPP session is MPP's payment channel, on Tempo (TIP-1034).

- It locks one deposit in escrow.
- It pays each request from the deposit by voucher. A voucher is a signed running total the seller may claim.
- The seller settles from the escrow on-chain, one settlement covering many vouchers.
- When the session closes, the rest comes back.

As on every channel, each money movement is one receipt ([Payment channels: many requests, one deposit](../channels.md)).

Pay through pympp's session manager, with Provo as its transport, `session_transport(signer, policy=…)`. Each paid request runs in a `payment()` block, as on every rail. `p.receipts` holds the block's receipts, oldest first. There are two when the request opened or topped up the channel: the deposit's, then its own. Otherwise there is one. Save them all, in order.

After the close, `resolve_session()` reads the escrow's events on-chain. It returns what happened since your receipts, linked after the newest. Here that is the close's settlement and what came back.

<!-- example:rails-mpp-session -->
```python
import asyncio
import json
import os
from pathlib import Path

from mpp.methods.tempo import TempoAccount
from mpp.methods.tempo import client as tempo

from linkhash.provo import NO_POLICY, LocalSigner, payment
from linkhash.provo.rails.mpp import MPPConfig, resolve_session, session_transport

TEMPO_RPC = "https://rpc.moderato.tempo.xyz"  # Tempo's testnet
signer = LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"]))
account = TempoAccount.from_key(os.environ["TEMPO_PRIVATE_KEY"])

saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []

def keep(new):
    with saved.open("a") as f:
        for r in new:
            receipts.append(r.to_dict())
            f.write(json.dumps(receipts[-1]) + "\n")

async def main():
    transport = session_transport(signer, policy=NO_POLICY)  # every request the session sends goes through Provo
    async with tempo.session_manager(account=account, max_deposit="0.1", rpc_url=TEMPO_RPC, transport=transport) as m:
        for _ in range(3):
            with payment(
                agent_name="trip-agent",
                idempotency_key=f"trip-{len(receipts) + 1}",
                prev_hash=receipts[-1]["receiptHash"] if receipts else None,
            ) as p:
                await m.fetch("https://optimizer.example/session")
            keep(p.receipts)  # the first request's two: its deposit's, then its own
        await m.close()  # no block: the seller settles and the rest comes back, on-chain

asyncio.run(main())
config = MPPConfig(rpc={42431: TEMPO_RPC})
keep(resolve_session(receipts, prev_hash=receipts[-1]["receiptHash"], signer=signer, config=config))
print(*[r["outcome"]["status"] for r in receipts[-6:]])
```
<!-- /example:rails-mpp-session -->

It prints:

```text
escrowed pending pending pending settled released
```

The deposit (0.05 pathUSD, the seller's suggested deposit) and the three requests (0.01 each) are written as they happen. The seller's settlement at the close (0.03) and what came back (0.02) are written when you ask.

**Through `apay`.** `mpp.session(signer, account=…, policy=…, max_deposit=…, rpc_url=…)` is pympp's session manager on Provo's transport. It is ready for `await provo.apay(url, rails=[session], …)`.

- Each request is a call of its own, with its receipts in `p.receipts` as above.
- Open it and close it as you would pympp's, with `async with session as m:` … `await m.close()`. Then call `resolve_session()`.
- From a config, `rails.session()` makes the same session. It uses the Tempo method's key, chain and RPC, and the limits in its `session` (the config above). [Payment channels](../channels.md) has that program, beside x402's channel.
- A session doesn't quote, since it pays by voucher. Ask the price with an MPP charge client, `mpp.attach`.

What to know about sessions:

- **The rules are every rail's.** Outside a block, a session's challenge isn't paid (`NoPaymentBlock`). Each block holds one paid request. A top-up you make yourself, `await m.top_up("0.05")`, goes in a block of its own.
- **The deposit is decided after pympp signs it,** or before, when a vault signs it. pympp sizes it inside its session method, from `max_deposit`, `top_up_amount` and the seller's `suggestedDeposit`. So your policies ([Your own limits](../limits.md)) check each deposit at what its signed transaction moves, as it leaves for the seller. Only the seller can broadcast it, so a refused deposit never moves.
- **One writer, one request at a time.** A session's running total lives in its manager, so one instance of your agent pays through it. Instances that share your agent's name each open their own ([Payment channels](../channels.md)). pympp refuses a second request in flight on one session, before anything is paid (below).
- **A crash** between sending a step and the block's end loses that step's receipt, as on every rail. This is the crash gap ([Managing your chain](../your-chain.md#managing-your-chain)). A lost deposit's transfer is still on-chain. `check_on_chain` lists transfers no receipt names, and `resolve_session()` records a deposit whose reply was lost once the chain shows it.

**Tempo sessions: what to know.** These are Tempo's and pympp's (0.22.0) rules, as they behave on Moderato.

- **The escrow** is TIP-1034's precompile, `0x4d50500000000000000000000000000000000000`, on Moderato as on mainnet. Its close grace period is 900 seconds. Once the payer asks to close, the seller has that long to settle what it was promised. After that, the payer can withdraw the rest.
- **The opening deposit** is the seller's `suggestedDeposit`, capped by your `max_deposit`. When a request would go past the deposit, pympp tops it up first, never past `max_deposit`. The top-up is `top_up_amount`, else the seller's suggestion, else the shortfall. Set `top_up_amount` to choose the size of each later deposit.
- **pympp's own default for `max_deposit` is none,** which means the seller's suggested deposit, uncapped. `rails.session()` needs one, from the config's `session` or the call.
- **Fees.** The payer pays the fees of its deposits, in the stablecoin. The seller pays those of its settlements and its close.
- **Reading the logs.** `resolve_session()` asks the RPC for the escrow's logs from the session's first deposit on. It asks in ranges of `MPPConfig(log_range=…)` blocks, 50,000 by default. Lower it for an RPC that caps `eth_getLogs`.
- **Timeouts.** pympp's session manager makes its own httpx client, with httpx's default timeout of 5 seconds. Give a request longer with `await m.fetch(url, timeout=…)`. An open waits for its deposit to land.
- **Transport options.** `session_transport(signer, policy=…, **options)` takes the transport's options (`verify`, `cert`, `http2`, `proxy`), not the client's. A `timeout` there raises `TypeError`.
- **One request at a time.** pympp's session manager raises `RuntimeError` for a second request while one is in flight: "a request is already in flight; concurrent requests on one manager are not supported". It raises before anything is paid, so there is no receipt. Through `apay()`, that call returns with the error in `p.error`.

## Testing against Tempo

- **With no money:** use Tempo's testnet, Moderato, where its faucet gives test pathUSD. pympp's own charge and session servers make a seller to pay.
- **Provo's own tests** pay pympp's servers there. Offline, they pay local stand-ins, as this page's examples do. See [Tests](../contributing.md#tests), with the wallets in [Setting up testnets and keys](../testnets.md).
