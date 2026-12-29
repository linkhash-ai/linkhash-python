# Getting started

This page takes you from nothing to an agent that pays on x402 and keeps its receipts:

1. [A first receipt](#quickstart-in-5-minutes), checked, with no wallet.
2. [Install](#install) Provo and the x402 SDK.
3. [A config](#the-config-provosetup) that names your keys, and `provo.setup()`.
4. [One call](#pay-on-any-rail), `provo.pay()`, for each payment, and `provo.quote()` to see the price first.
5. [Your limits](#your-limits-and-the-users-mandate), given once, at `setup()`.
6. [Keeping your receipts](#keep-your-receipts-and-check-them), and checking them.

A **receipt** is Provo's signed record of one payment attempt. Each receipt carries the hash of the one before it, so your receipts form a **chain**: an edited, missing or forged receipt breaks it. A **rail** is one way an agent can pay, such as x402, MPP or a card.

Every program here needs only x402's SDK. The other rails use the same `pay()`, and each has a page of its own ([the rails](rails/README.md)). [Every rail at once](every-rail.md) pays for a trip on all five rails under one budget.

## Quickstart in 5 minutes

You need Python 3.12 or later, git, and [uv](https://docs.astral.sh/uv/getting-started/installation/). Install uv with `brew install uv`, or `curl -LsSf https://astral.sh/uv/install.sh | sh`.

You don't need a wallet, funds or an account. The quickstart folder has a local seller that asks for 0.01 USDC the way a real x402 seller does, but settles nothing.

```bash
git clone https://github.com/linkhash-ai/linkhash-python.git
cd linkhash-python/examples/quickstart
uv run python first_receipt.py
```

The first run installs what it needs, which takes a few seconds. It then pays the local seller, and prints what it bought and your receipt's hash:

```text
Lisbon: sunny, 24°C (made up)
settled sha256:1d9c…
```

Run it a second time, and the new receipt links to the first. Then check both receipts with only the public key:

```bash
uv run provo verify receipts.jsonl --receipt-signer-key agent.pub
```

<!-- output:quickstart-verify -->
```text
receipts file: receipts.jsonl
receipts: 2 in 1 chain        links: intact        signatures: all valid
first:   rcpt_01a1d1b50c8470e5893a1b3fd4a478ff (2026-11-12)    last: rcpt_01a1d1b51069711cba4ed90aa48e34f0 (2026-11-12)
statuses: settled 2
result:  OK
```

Now edit `receipts.jsonl`. For example, change an `"amount"` in the first receipt. Run `provo verify` again. It reports `BROKEN` at that receipt, gives its line, and exits 1:

<!-- output:quickstart-broken -->
```text
receipts file: receipts.jsonl
result:  BROKEN at rcpt_01a1d1b50c8470e5893a1b3fd4a478ff (line 1): hash mismatch
```

**What it does.** The folder's `provo.json` is its config. It says who the agent is and how it pays, here x402 on Base Sepolia. Each key is named by the file that holds it:

```json
{
  "$schema": "../../specs/provo-config.schema.json",
  "agent": {"name": "quickstart-agent", "receipt_signing_key": "agent.seed"},
  "x402": {"networks": [{"network": "eip155:84532", "payer_key": "payer.key"}]}
}
```

This is the whole of `first_receipt.py`:

<!-- example:quickstart -->
```python
import json
import os
from pathlib import Path

from eth_account import Account
from linkhash import provo
from linkhash.provo import LocalSigner

import seller  # this folder's local seller: it fakes settlement, so no wallet or funds are needed


def owner_only(path, text):  # created 0600: never readable by others, even for a moment
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(text)


# 1. The keys provo.json names, made once and kept: your receipt key (keep agent.seed secret), and a
#    throwaway payer key (the local seller accepts any signed payment).
if not Path("agent.seed").exists():
    owner_only("agent.seed", LocalSigner.generate().seed().hex())
if not Path("payer.key").exists():
    owner_only("payer.key", Account.create().key.hex())

# 2. Every rail provo.json sets up, attached with your receipt key: here, x402 on Base Sepolia. Every
#    setup names its policy; this first run sets no limits yet, so it passes NO_POLICY.
rails = provo.setup("provo.json", policy=provo.NO_POLICY)
pem = provo.public_key_pem(rails.signer.public_key())
Path("agent.pub").write_text(pem)  # share it: whoever checks your receipts needs it

# 3. Your receipts: a file. The newest one's hash links the next receipt to it.
receipts = Path("receipts.jsonl")
saved = receipts.read_text().splitlines() if receipts.exists() else []
last_hash = json.loads(saved[-1])["receiptHash"] if saved else None  # None starts a new chain

# 4. One paid request, one receipt.
url = seller.start()
p = provo.pay(url, idempotency_key=f"quickstart-{len(saved) + 1}", prev_hash=last_hash, rails=rails)

with receipts.open("a") as f:  # every receipt the call made, paid or not
    for r in p.receipts:
        f.write(json.dumps(r.to_dict()) + "\n")
p.raise_for_status()  # PaymentNotSettled: p.receipt.status says failed or unknown, p.receipt.error what to do
assert p.receipt is not None  # its seller asks to be paid, so the payment made one
print(p.response.json()["forecast"])
print(p.receipt.status, p.receipt.receipt_hash)
```
<!-- /example:quickstart -->

- **Your files:**
  - `agent.seed` is your receipt key. Keep it secret, and reuse it.
  - `agent.pub` is its public key. Share it with whoever checks your receipts.
  - `payer.key` is the throwaway payer's key. A real one holds your funded wallet's key.
  - `receipts.jsonl` holds your receipts.
- **What Provo adds:**
  - A config that names your keys.
  - `provo.setup()`, called once, with the policy that decides its payments. Here there is none, said outright with `policy=provo.NO_POLICY`.
  - `provo.pay(...)` for each payment.

  `setup()` builds the x402 client the config describes, with the official x402 SDK, and attaches Provo to it. If you already have an x402 client, attach it instead: see [Pay through x402](rails/x402.md#pay-through-x402). Underneath, `pay()` opens a `payment()` block, as [Why a `payment()` block, and not `attach()` alone](rails/README.md#why-a-payment-block-and-not-attach-alone) explains.
- **Paying a real seller:** use its URL instead of `seller.start()`, and put your funded payer key in `payer.key` ([Pay through x402](rails/x402.md#pay-through-x402)).
- **In your own project:** install Provo and the x402 SDK ([Install](#install)), then bring a `provo.json` and the lines above.

**If it fails,** [When something goes wrong](troubleshooting.md) lists what can go wrong, and what to do.

## Install

Provo needs Python 3.12 or later. Provo itself depends only on `cryptography`:

```bash
pip install linkhash-provo    # from linkhash import provo
```

Note that `pip install provo` installs someone else's package.

Then install the SDK of each rail you pay on, one line each, at the version Provo is tested against. This page needs only the first line, x402's:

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

**x402's extras:**

- **`httpx` and `requests`, both.** `pay()`, `apay()` and their quotes go through x402's async client, which uses httpx. So does batch settlement's `refund()`. The client `setup()` hands you for your own calls, `rails.x402`, is the sync one, which uses requests.
- **The networks you pay on:** `evm`, `svm` for Solana, or `tvm` for TON.
- **`extensions`.** With it, a seller that asks for x402's payment identifier gets your idempotency key as the payment's id ([Your idempotency keys](your-chain.md#your-idempotency-keys)).
- **Leave out x402's `mcp` and `all` extras if you also pay UCP over MCP.** They need an MCP SDK older than 2.0 (`mcp<2`, the x402 SDK's rule), and UCP's MCP binding is tested on 2.3.0.

Why each SDK is pinned to an exact version is in [Pinned SDK versions](reference.md#pinned-sdk-versions). To try a newer version of one, [Checking a newer SDK](reference.md#checking-a-newer-sdk) shows `provo-sdk-check`, which checks whether newer versions of the payment SDKs still work with Provo.

## The config: `provo.setup()`

`provo.setup(config, policy=…)` reads one config and builds every client you would otherwise set up by hand. It attaches each client to Provo with your receipt key and the policy that decides its payments. Pass what it returns to `pay()` as `rails=rails`.

`policy=` is required. Give it your limits ([Your limits, and the user's mandate](#your-limits-and-the-users-mandate)), or `provo.NO_POLICY` to pay with no limits, said outright.

Here the config sets up x402 alone. The same file can set up the other rails too ([every rail's config](every-rail.md#every-rails-config)).

The config is a JSON file, `provo.json`, or the same content as a dict. Its schema is [`specs/provo-config.schema.json`](../specs/provo-config.schema.json). Name the schema in the file's `"$schema"` field, as the quickstart's config does (`"$schema": "../../specs/provo-config.schema.json"`). Your editor then checks the file and completes its fields.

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

Line by line:

- **`agent`:** the agent's name, which goes on each receipt, and `receipt_signing_key`. That is Provo's own key, 32 bytes in hex, which signs the receipts.
- **`x402.max_amount_per_payment`:** the x402 SDK's own cap per payment, in dollars, on the tokens it knows. When you write none, the SDK's default is `"$1"`. `false` turns the cap off.
- **`x402.networks`:** each network you pay on, with its payer's key and its CAIP-2 id. CAIP-2 is the standard chain id format: `eip155` is EVM, `solana` is Solana, and `tvm` is TON. Here it is Base Sepolia. Several networks go in one client, and a seller's 402 says which it takes.

No key is ever written in the config. Each key is named by where it is. A relative path written in the config is read from the config file's folder, or from the current folder for a dict. One that an environment variable holds is read from the current folder:

| Where the key is | In the config |
|---|---|
| A file that holds it | `"keys/evm.key"` |
| A field of a JSON file | `{"file": "wallets.json", "field": "evm_payer.key"}` |
| An environment variable | `{"env": "EVM_PRIVATE_KEY"}` |
| A file whose path is in an environment variable | `{"file": {"env": "EVM_KEY_FILE"}}`, or with `"field"` for a JSON file |

The last form keeps your own paths out of a config you share.

**Before it runs, put each key where the config says:**

1. **Your receipt key,** made once and kept. A new key on each run signs receipts that nobody can check against the old ones. This command makes it, readable by you alone:

   ```bash
   (umask 077 && mkdir -p keys && python -c "from linkhash.provo import LocalSigner; print(LocalSigner.generate().seed().hex())" > keys/agent.seed)
   ```

2. **Your payer's key** in `keys/evm.key`: your wallet's private key, in hex, readable by you alone (`chmod 600 keys/evm.key`). Like ssh, `setup()` warns about a key file that others on the machine can read or change, and still reads it.
3. **The URLs the programs pay are placeholders.** `https://api.example.com/data` stands for your seller.

`provo.setup()` reads every key once, when it is called. A key it can't find raises `ValueError`. The error names the field and where it looked, never the key: `x402.networks[0].payer_key: can't read /home/you/agent/keys/evm.key`.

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

It prints:

```text
['x402']
[('x402', 'settled'), ('x402', 'settled')]
True
```

`keep(p)` and `this_payment()` are the bookkeeping every payment needs. [Managing your chain](your-chain.md#managing-your-chain) says why each matters.

- **Where the config is found.** With no config given, `provo.setup()` reads the file that `$PROVO_CONFIG` names, else `./provo.json`, else `~/.provo/config.json`. A path or a dict you pass wins.
- **Environment variables.** Provo reads the process's environment and nothing else. Export the variables in the shell that runs your program, or load a `.env` file into the environment before `setup()`, with python-dotenv's `load_dotenv()` for example.
- **One config, many machines.** The config holds no key, so you can commit it and share it. Each machine, such as your laptop, CI or a server, sets its own variables and keeps its own files. Name each file by a variable, and set the variable on each machine:

  ```bash
  export WALLETS_FILE=~/secrets/wallets.json   # read by {"file": {"env": "WALLETS_FILE"}, "field": "evm_payer.key"}
  export PROVO_CONFIG=config/staging.json      # a config per environment
  ```
- **What it checks.** `setup()` checks every field against the schema when it reads the config.
  - An unknown or missing field, a key it can't read, or a network it can't pay on raises `ValueError`. The error names the field by its path, such as `x402.networks[0].payer_key`, and where it looked, never the key.
  - Amounts are strings (`"$1"`), never JSON numbers.
  - A rail whose SDK isn't installed raises `ImportError`, saying what to install. UCP's MCP SDK is the exception: it is asked for at the first checkout over MCP.
- **What's set up.** `rails.list_rails()` names each rail Provo knows, `configured` or `unconfigured`, with the networks it pays on.

**Every field, and `setup()`'s own arguments,** such as a signer of yours, request signatures, your own MCP client or LinkHash's hosted vault (it isn't open yet: [join the waitlist](https://www.linkhash.ai/#join)), are in the [Reference](reference.md#the-config-every-field).

**Sync and async.**

- **The sync client is made once.** x402's sync client is `rails.x402`, a `requests.Session`. It is made once and kept, and you can use it for `payment()` blocks of your own too.
- **The async client is made for each call.** x402's async client needs x402's `httpx` extra. It is made for each `await provo.apay(…)` or `await provo.aquote(…)` call, in that call's event loop, and closed when the call ends.
- **`provo.pay(…)` and `provo.quote(…)` use async clients too.** With these rails, each call makes its own and runs them to completion, for MPP as for x402. Only a card has no async client. `rails.x402` is only for your own blocks. A sync app can also run each payment in its own `asyncio.run(...)`.
- **Connections to the seller.** Each such call opens its own connections to the seller. To keep them open between calls, pass `setup(…, connections=…)`. That is a `provo.SellerConnections` of yours, whose `lent()` gives each call's client an httpx transport. The library keeps no pool.
- **What `apay()` awaits.** For x402 and MPP charges, `apay()` awaits your receipt signer and receipt store when they have async methods, so the event loop keeps running meanwhile. With LinkHash's hosted services, which aren't open yet, it also awaits the policy engine, and for x402 the vault. An MPP payment waits for the vault on the loop, except by its Stripe method. Checkouts await the policy engine too. [Join the waitlist](https://www.linkhash.ai/#join) and we'll notify you when they're ready.

What each rail takes is in [the rails](rails/README.md).

**Payments at once.** Threads and tasks can share one `Rails`. Each payment is its own block, so their receipts don't mix, and each async call makes its own clients.

The rails' policy decides each payment, as it always does ([Several policies, and payments at once](limits.md#several-policies-and-payments-at-once)). A payment channel is the exception: it pays one request at a time ([Payment channels](channels.md)).

## Pay on any rail

`provo.pay()` is one call on every rail, and what you give it says what is paid. This page pays the first row of this table. Each rail's page has the rest:

| You pay | The call | In depth |
|---|---|---|
| A URL that answers 402 (x402, MPP) | `pay(url, rails=rails, …)`, or `await apay(…)` | [Pay through x402](rails/x402.md#pay-through-x402), [MPP](rails/mpp.md) |
| A checkout (UCP, ACP) | `pay(url, rails=rails, options=provo.ucp(cart=…), …)`; ACP's: `provo.acp(cart=…, merchant=…)` | [ACP](rails/acp.md), [UCP](rails/ucp.md) |
| A card, at any merchant | `pay(url, rails=rails, options=provo.card(card_id, charge=…), …)` | [Cards](rails/cards.md) |
| A payment channel | x402's batch settlement: `pay(url, rails=rails, …)`, its network set up with `batch_settlement`; an MPP session: `await apay(url, rails=[session], …)`, with `session = rails.session()` | [Payment channels](channels.md) |

Every call takes three things that link the payment into your chain:

- **`idempotency_key`:** yours, one for each payment, kept the same across its retries. A prefix for each task groups them ([Your idempotency keys](your-chain.md#your-idempotency-keys)).
- **`prev_hash`:** the newest receipt's hash, or `None` to start a chain.
- **`agent_name`:** the config's, when you leave it out.

It returns the payment, `p`. Save its receipts, `p.receipts`, in order. There is usually one. A call that tried more than one option, or a channel's first request, makes more.

**Before paying over x402 or MPP, Provo asks the seller once, unpaid,** to read its price and terms.

- That request goes through a plain copy of your first client, with its headers, auth, cookies and TLS settings. It never goes through your client itself, which would pay.
- A 402 that arrives after a redirect is not replayed.

A request that isn't a plain GET is `provo.http(url, method=…, headers=…, params=…, json=…, data=…, timeout=…)`, passed where the URL goes. On x402 and MPP, `max_bytes=…` reads at most that much of the seller's answer, 64 MiB by default, and `p.response.truncated` says whether it was cut. Anything else, such as auth, cookies or TLS, belongs on the client:

<!-- example:basics-http -->
```python
from linkhash import provo

rails = provo.setup("provo.json", policy=provo.NO_POLICY)  # the config above
report = provo.http("https://api.example.com/data", headers={"X-Report": "weekly"}, timeout=30)
p = provo.pay(report, rails=rails, idempotency_key="report-1", prev_hash=None)
print(p.receipt.status, p.response.status_code)  # the seller saw the header
```
<!-- /example:basics-http -->

It prints:

```text
settled 200
```

**To see the price first,** call `quote()`. It asks the seller once and pays nothing.

- `q.rail` is the rail that would pay, and `q.offer` its terms.
- `q.payable` says whether `pay(q)` will pay them.
- `q.alternatives` holds a quote for every other option.

Then `pay(q)` signs exactly the terms quoted, without asking the seller again (a UCP or ACP checkout is read again first, then paid). The policy your rails were set up with decides again at that moment:

<!-- example:basics-quote -->
```python
from linkhash import provo

rails = provo.setup("provo.json", policy=provo.NO_POLICY)  # the config above
q = provo.quote("https://api.example.com/data", rails=rails)  # asks the price, pays nothing
print(q.rail, q.status.value, q.offer["amount"], q.payable)
p = provo.pay(q, rails=rails, idempotency_key="data-quoted-1", prev_hash=None)  # those terms, with no new ask
print(p.receipt.status, p.receipt.to_dict()["intent"]["maxMoney"])
```
<!-- /example:basics-quote -->

It prints:

```text
x402 offered {'amount': '0.01', 'currency': 'USDC'} True
settled {'amount': '0.01', 'currency': 'USDC'}
```

A quote holds nothing, and your limits decide again when you pay.

- **An offer your policy refuses** keeps the status `offered`, with `q.verdict` saying `deny` and `q.payable` false.
- **A seller that can't be reached** is `unavailable`, and `q.error` says why.
- **A quote that can't be paid,** or that has expired, is refused by `pay(q)` with `provo.QuoteNotPayable`. Nothing is sent, and there is no receipt. If the seller itself no longer takes its terms, the receipt says so.
- **The quoted price is the payment's own ceiling.** A checkout whose total rose since the quote isn't paid. Its receipt is `failed` · `price_exceeded`, and `pay(q)` raises `provo.PriceExceeded`, a kind of `PolicyBlocked`, before your policy is asked.

**Your options, in your order.** `options=` lists what you may pay with: `"x402"`, `"mpp"`, `provo.ucp(…)`, `provo.acp(…)` or `provo.card(…)`. `pay()` tries them in the order given, with no quote first, since passing them is your decision. Each try is a `payment()` block of its own. All of them are under your one idempotency key and linked in one chain, until one pays:

- **The merchant doesn't take an option.** Its 402 doesn't name the rail, your client can't pay the terms it asks, the business opens no checkout, or its payment provider can't take the credential your step makes. This is only logged, with no receipt, and `pay()` tries the next option.
- **Your policy or the user's mandate refuses it, or it is declined with nothing moved.** That try gets its receipt, `policy_blocked` or `failed`, and `pay()` tries the next option.
- **Your policy asks for a person's approval.** `pay()` stops there and raises `provo.ApprovalRequired`, whichever option it was. It doesn't try the next one.
- **`pay()` stops at the first option that pays.** It also stops at one that is pending as you asked, such as a card kept open. It stops whenever money may have moved: `pending`, `settlement_unknown`, or MPP's push-mode refusal, the one `failed` that moved money. And it stops when the merchant doesn't answer at all, since the next option would go to it as well.
- **So under one key,** `verify` sees at most one `settled` receipt, and the rest refused or failed. It refuses a key settled twice.
- **The result.** `p` is the last try, and `p.receipts` holds every receipt the call made. If the last try was refused, `pay()` raises `PolicyBlocked` with all the receipts on `e.payment`. If the merchant takes none of your options, `pay()` raises `provo.NoRailOffered`, naming each option and why, with no receipt.

With no options, Provo makes the list. It takes the URL rails your rails pay, x402 and MPP, in your config's `preferred_rails` order. It asks the merchant once, unpaid. The merchant's 402 names every rail it takes, with its terms on each, and each rail reads that one answer, so nothing is asked twice.

Inside one option, Provo chooses what the protocol leaves open, and each rail's page says how. [Your options, in your order](every-rail.md#your-options-in-your-order) has a program in which the budget refuses x402, and then a card pays.

**Reading the result:**

| | What it is |
|---|---|
| `p.receipt` | The signed receipt: save it, paid or not. `p.receipt.status` says what happened (`settled`, `failed`, `settlement_unknown`, …), `p.receipt.error` says why (POV's `code`, `retryAction` and `message`), and `p.receipt.outcome`, a dict, holds all of it. It is `None` when the URL asked for no payment, or when the seller couldn't be reached. Then nothing was asked to be paid, so nothing was decided or signed. `p.error` says why the seller couldn't be reached, and is `None` when it asked for no payment |
| `p.ok`, `p.raise_for_status()` | `p.ok` is true when the payment didn't fail and isn't `settlement_unknown`. It paid, it is pending as asked (like a channel's voucher), or the seller asked for no payment, in which case there is no receipt. A seller that can't be reached isn't ok: there is no receipt, and `p.error` is set. `raise_for_status()` raises `provo.PaymentNotSettled`, with the payment on it, when the payment failed, or may have been made (`settlement_unknown`: resolve that one, never pay it again). With no receipt, it raises the error that ended the request, as it is. Otherwise it returns `p` |
| `p.response` | The reply, a `provo.Reply` on every rail. `status_code`, `headers`, `text` and `json()` read it the same way whichever client gave it: the seller's reply, a checkout's (also as `p.checkout`), or for a card, your charge step's answer. `raw` is that client's own object. With no reply, because an error ended the request first, `raw` is `None` and `json()` says so. In a `payment()` block of your own, the rail you paid through fills it in. A card's reply isn't seen, so set it yourself |
| `p.error` | What ended the request instead: a lost reply, the rail's refusal, or a seller that couldn't be reached. `None` when nothing did |
| raises | A refusal before anything is sent, on the last option tried, raises `provo.PolicyBlocked`. A policy that asks for a person's approval raises `provo.ApprovalRequired` at once, on any option. Each has the payment and every receipt of the call on `e.payment`. `PolicyBlocked` covers your policy, the user's mandate (as `MandateViolation`), and the rail's own cap, such as the x402 SDK's spend controls or pympp's `max_amount`. A merchant that takes none of your options raises `provo.NoRailOffered`, with no receipt. A mistyped argument, or an option whose rail isn't set up here, raises `TypeError` or `ValueError` before anything is sent. So does a card given to `apay()`, or a client you attached of the wrong kind: async for `pay()`, sync for `apay()`. Any other error that ends the call after an option was tried has the receipts made so far on `e.payment`: save them |

## Your limits, and the user's mandate

Make a **policy** once: the limits on what the agent may pay. Give it to `setup()` as `policy=`, or give a list of policies, which decide in that order.

- The policy decides every payment made through those rails, on every rail, before anything is sent.
- Each limit is in one currency.
- It also holds what payments running at once may charge, so together they can't overspend it ([Your own limits](limits.md)).

A refusal raises `PolicyBlocked`, with its receipt on `e.payment`:

<!-- example:basics-limits -->
```python
import json
from pathlib import Path

from linkhash import provo

saved = Path("limit-receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []
limits = provo.policy(policy_id="briefs", budget={"USDC": "0.01"}, receipts=receipts)  # made once, for every payment
rails = provo.setup("provo.json", policy=limits)  # the config above, under your limits

for _ in range(2):
    try:
        p = provo.pay(
            "https://api.example.com/data",
            rails=rails,
            idempotency_key=f"brief-{len(receipts) + 1}",
            prev_hash=receipts[-1]["receiptHash"] if receipts else None,
        )
    except provo.PolicyBlocked as e:  # refused before anything was signed
        print("refused:", e)
        p = e.payment
    receipts.append(p.receipt.to_dict())  # the refusal is a receipt too: keep it, linked
    with saved.open("a") as f:
        f.write(json.dumps(receipts[-1]) + "\n")
print([r["outcome"]["status"] for r in receipts], "left:", limits.left)
```
<!-- /example:basics-limits -->

It prints:

```text
refused: policy briefs: budget, remaining:0 (0.01 USDC would pass the budget of 0.01 USDC, 0 USDC left)
['settled', 'policy_blocked'] left: {'USDC': '0'}
```

The user's **AP2 mandate** is their signed permission to spend. It doesn't decide an x402 payment. It applies only on a UCP checkout that carries it, after your policy ([AP2 mandates](mandates.md)). On x402, your policy decides alone.

## Keep your receipts, and check them

Provo keeps nothing between calls, so the receipts are yours to keep:

- **Save each receipt,** paid or not, and pass the newest one's hash as the next payment's `prev_hash`. Every example above does it in a few lines ([Managing your chain](your-chain.md#managing-your-chain)). For payments at once on one chain, link each receipt when you save it ([Many instances, processes and machines](production.md#many-instances-processes-and-machines)).
- **Check them** with only the public key, from the shell or in code with `provo.verify(receipts, [public_key])` ([Checking receipts](your-chain.md#checking-receipts)):

  ```bash
  provo verify receipts.jsonl --receipt-signer-key agent.pub
  ```

- **A reply that never came back** is `settlement_unknown`. The payment may have gone through, so never pay it again. `resolve()` asks the rail later ([Lost replies: `resolve()`](rails/x402.md#lost-replies-resolve)).
