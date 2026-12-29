# Your chain

Every receipt links to the one before it, so your receipts form a **chain**. Anyone with your public key can check it.

Provo keeps nothing between payments, so the chain is yours to keep. You do four things:

1. Save each receipt.
2. Pass the newest receipt's hash into the next payment.
3. Close the receipts that were left open.
4. Check the chain when you need to prove what was paid.

This page covers those in order: keeping the chain whole ([Managing your chain](#managing-your-chain)), your idempotency keys, closing open receipts, checking receipts with anchors and publications, and money that came back. The examples pay through x402, as [Getting started](getting-started.md) does. The chain works the same on every rail.

## Managing your chain

Each receipt's `prevReceiptHash` is the hash of the one before it, back to the first, `"genesis"`. Provo signs each link, but it can't see the chain, so keeping it whole is up to you. These are the ways it goes wrong:

| Gotcha | What happens | What to do |
|---|---|---|
| **The SDK refuses, and its error leaves the `with` block** | The lines after the block never run. The receipt isn't saved, and `last_hash` doesn't move | Save the receipt in a `finally` ([the full pattern](#the-full-pattern)) |
| **The seller doesn't ask for a payment, or can't be reached** | `p.receipt` is `None`, so `p.receipt.receipt_hash` raises `AttributeError`. A seller that can't be reached when it is first asked is no payment. `p.error` says what ended it, `p.ok` is false, and `p.raise_for_status()` raises that error. When the seller asked for no payment, `p.error` is `None` and `p.ok` is true. A checkout's business that can't be connected to later, at `complete`, makes a `failed` receipt instead | Check for `None`, and keep `last_hash` as it was |
| **You move `last_hash` on before the receipt is saved** | A crash in between leaves the next receipt pointing at one you don't have. `verify` reports a gap | Save first, durably. Then move `last_hash` |
| **Two payments start from the same `last_hash`**, from threads, async tasks or two processes | Both link to the same receipt, and `verify` reports a fork | Make one payment at a time per chain with a lock, keep a chain per instance, or link each receipt when you save it ([Many instances, processes and machines](production.md#many-instances-processes-and-machines)) |
| **You pay from a worker thread** | A thread doesn't inherit the open `payment()` or `mandate()` block. They are context variables, which asyncio tasks inherit and threads don't. An attached client refuses to pay where no block is open, with `NoPaymentBlock`. On x402 it is the SDK's `PaymentError`, saying `no payment() block is open here`, and on cards a `RuntimeError`. A block the worker opens itself isn't under your `mandate()` | Run the worker's work in your context, with `pool.submit(contextvars.copy_context().run, work)`. Linking is still yours, as in the row above |
| **Your `agent_name` includes a version**, such as `briefing-agent/1.4.0` | If you pick the head by the full name, each release starts a new chain | Pick the head, your `last_hash`, by the name without the version: the part before `/` |
| **You pass `None` again by mistake**, after a lost `last_hash` or a restart | A second chain starts. `verify` passes, and only `report.chains` shows it | Store `last_hash` with the receipts. After a restart, take it from your newest saved receipt |
| **A receipt in the middle goes missing** | `verify` reports a gap at the next one | Keep every receipt, including `failed` and `settlement_unknown` ones |
| **Receipts are cut off at the end** | The shorter chain still verifies (PRF §8.4) | Hold the newest hash somewhere the payer can't change, such as another service or another party, and check against it |
| **Storage changes a value**, such as a number turned into a float or a time reformatted | The hash no longer matches, so `verify` fails. Key order and whitespace don't matter | Store the receipt as JSON text, or Postgres `jsonb`, exactly as `to_dict()` returns it |
| **You rotate your receipt key** | Older receipts name the old key, so `verify` with only the new key fails | Keep every public key you've used, and give them to `verify` as one list, oldest first ([Many instances, and a rotated key](#many-instances-and-a-rotated-key)) |
| **You retry a `settlement_unknown` payment with a new idempotency key** | The money may already have moved, so you could pay twice | Resolve it first ([Open receipts](#open-receipts-closing-them)). `verify` flags an idempotency key that settled twice |
| **You reuse an idempotency key for a new payment** | Provo can't see earlier payments, so it doesn't stop you | Use a fresh key per payment. Reuse one only for the same payment ([Your idempotency keys](#your-idempotency-keys)) |
| **The process dies after the payment is sent, before the block ends** | No receipt exists. This is the crash gap. The rail's own history still has the payment | Write your own note of the idempotency key before paying, and check the rail for it after a restart |

### The full pattern

This pattern handles four of the table's rows, and gives each payment a key of its own:

- It saves the receipt even when the SDK raises.
- It skips a payment that wasn't charged.
- It saves before moving `last_hash` on.
- After a restart, it takes `last_hash` from the newest saved receipt instead of starting over.

Provo makes one receipt per `payment()` block, so wrap each payment like this:

<!-- example:chain -->
```python
import json
import os
import uuid

from eth_account import Account
from x402 import x402ClientSync
from x402.mechanisms.evm.exact import register_exact_evm_client
from x402.mechanisms.evm.signers import EthAccountSigner

from linkhash.provo import NO_POLICY, LocalSigner
from linkhash.provo.rails.x402 import attach, payment

RECEIPTS = "receipts.jsonl"                           # your store: a file here; a database table works the same

def save(receipt):
    with open(RECEIPTS, "a") as f:
        f.write(json.dumps(receipt.to_dict()) + "\n")
        f.flush()
        os.fsync(f.fileno())                          # on disk before the chain moves on

def newest_hash():
    """After a restart: the hash of the last receipt saved (one writer appends in order)."""
    try:
        with open(RECEIPTS) as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return None                                   # no receipts yet: start a new chain
    return json.loads(lines[-1])["receiptHash"] if lines else None

def pay(session, url, key, last_hash):
    """One payment. Returns (response, the new last hash). Saves the receipt even when the SDK raises."""
    p = response = None
    try:
        with payment(agent_name="briefing-agent", idempotency_key=key, prev_hash=last_hash) as p:
            response = session.get(url)
    finally:
        if p is not None and p.receipt is not None:   # None: the seller didn't ask for a payment
            save(p.receipt)                           # first: save it
            last_hash = p.receipt.receipt_hash        # then: link the next one to it
    return response, last_hash

agent_seed = bytes.fromhex(os.environ["PROVO_AGENT_SEED"])   # your stored receipt key
client = x402ClientSync()
register_exact_evm_client(client, EthAccountSigner(Account.from_key(os.environ["EVM_PRIVATE_KEY"])))
session = attach(LocalSigner(agent_seed), client, policy=NO_POLICY)

last_hash = newest_hash()
key = f"brief-{uuid.uuid4().hex}"                     # a new key per payment; a retry of this payment keeps it
response, last_hash = pay(session, "https://api.example.com/data", key, last_hash)
```
<!-- /example:chain -->

With `provo.pay()`, save `p.receipts`, every receipt the call made, as the Quickstart does. A refusal before signing raises `PolicyBlocked`, with the receipts on `e.payment`. The pattern above is for your own `payment()` blocks.

It links receipts one at a time, as one writer does. For payments at once on one chain, or many instances of one agent, see [Many instances, processes and machines](production.md#many-instances-processes-and-machines).

### Your idempotency keys

An **idempotency key** is your name for one payment. Use one per payment, and keep it across that payment's retries, so a retry can't pay twice (POV §2).

Provo writes the key on every receipt of the payment. The receipt that resolves an open one keeps it too (PRF §3.3). Provo also sends the key on wherever the rail takes one, so the rail can drop a repeat. A header holds only printable ASCII, so a key with anything else, such as an accent, or with a space at either end, goes in a header as `provo_` and its SHA-256:

| Rail | Where Provo sends your key | What the rail does with a repeat |
|---|---|---|
| x402 | As the payment's id in x402's `payment-identifier` extension, when the seller's 402 declares it. Provo sends the key itself when x402 accepts it as an id, which takes 16 to 128 letters, digits, `-` and `_`. Otherwise it sends `provo_` and the key's SHA-256. This needs x402's `extensions` extra ([x402: Install](rails/x402.md#install)). A payment-identifier extension you registered on the client stays yours | A seller that keeps the ids answers a second payment with an id it has seen without charging again |
| MPP (Tempo) | Nowhere. pympp's Tempo client has no field for one | n/a |
| ACP | The `Idempotency-Key` header of the checkout's `complete` and `cancel`, cut to 255 characters, unless you set one | The merchant answers with its first answer (`Idempotent-Replayed: true`) |
| UCP | The `Idempotency-Key` header of `complete` and `cancel` (REST), or `idempotency-key` in their call's `meta` (MCP), cut to 255 characters, unless you set one | The business answers with its first answer |
| Stripe's shared payment tokens (ACP, UCP) | `Idempotency-Key: provo-spt:<a hash of the request>:<your key>` on the token request. The token's expiry is rounded up to the whole minute, so a retry within that minute sends the same request. A vault's token also never lasts past the engine's approval, rounded up the same way | Stripe returns the token it issued, not a second one. It refuses one key with other parameters, so each different request has a key of its own |
| Cards | `provo-card:<your key>`, when Provo issues a card for the purchase. That happens with `provo.card(limit=…)` and no card, or with `cards.issue`. On Stripe it is the idempotency key, and the card's `metadata.provo_idempotency_key`. On Lithic it is the `Idempotency-Key` header | Stripe returns the card it issued. Lithic's SDK doesn't list the header, but Lithic honors it, so a repeat gets the card it issued, not a second one |

**Group a task's payments with a prefix.** Don't reuse one key to tie payments together. A rail that drops repeats would answer the second payment with the first one's answer, and `verify` flags a key that settled twice.

Instead, give the task's payments one prefix, and each payment its own key: `trip-42_flight-out`, `trip-42_hotel-kyoto`, `trip-42_lounge-pass`. Keys of 16 to 128 letters, digits, `-` and `_` go unchanged to an x402 seller as the payment's id.

A task's receipts, on every rail, are then the ones whose key starts with its prefix: `[r for r in receipts if r["idempotencyKey"].startswith("trip-42_")]`.

## Open receipts: closing them

**A chain isn't whole until its open receipts are closed.** Some receipts are written before the answer is known. Either the reply was lost (`settlement_unknown`), or the money moves later, or a person has yet to approve the payment (`pending`).

Provo keeps nothing between calls, so nothing closes them for you. Ask the rail. Once it can tell, it returns a new receipt that closes the open one (PRF §3.3). Save it like any receipt.

Resolve a `settlement_unknown` payment before you try it again with a new idempotency key (POV §5.2). The money may already have moved.

| Open receipt | Close it with | Until you do |
|---|---|---|
| `settlement_unknown`, on any rail. The reply was lost after the payment was sent, or the rail can't say whether the money moved. On x402 that is a refusal that names a transaction, or a used authorization. On MPP it is `payment-outcome-unknown`. On ACP and UCP it is a checkout status their spec doesn't define, or an error that can't say, such as a 5xx | `rails.resolve(receipt, …)`, or the rail's own `resolve(receipt, …)`: [x402's](rails/x402.md#lost-replies-resolve), [MPP's](rails/mpp.md), [ACP's](rails/acp.md), [UCP's](rails/ucp.md) | The chain doesn't say whether the money moved, how much (`amountSettled`), or in which transaction (`railReference`). Your policies and the user's mandate count it at its maximum, `intent.maxMoney`. On a crypto rail, `check_on_chain` flags its transfer as one no receipt names, unless the receipt names the transaction. Paying again with a new idempotency key could pay twice |
| `pending` (`network`), an x402 payment sent to the chain and not yet confirmed | `rails.resolve`, or x402's `resolve` | Whether it was confirmed. It counts at its maximum meanwhile |
| `pending` (`payer_action`), an MPP payment the seller answered with a fresh challenge | Nothing: `resolve` returns `None` for it. Pay the new challenge, in a payment of its own ([MPP](rails/mpp.md)) | It counts at its maximum, after the challenge expires too |
| `pending` (`human_approval`), a payment your policy asks a person about | Nothing on the rail, since nothing was sent. Once approved, pay again under the same idempotency key ([Your own limits](limits.md#a-policy-engine-decides-policyurl)) | It counts nothing |
| `pending`, an ACP or UCP checkout waiting on the buyer or on the business. The buyer may owe a 3-D Secure check or an escalation | `rails.resolve`, or the rail's `resolve` | How the checkout ended: completed at some total, or canceled. It counts at its maximum meanwhile |
| `pending`, a card purchase authorized but not yet captured, or with no charge yet (`keep_open=True`) | `rails.resolve`, or the issuer's `resolve` ([Cards](rails/cards.md)) | What the card was charged. Resolve it before the card pays for something else, since the next purchase's charge can't be told from this one's |
| `pending`, each request paid through a payment channel. These are always pending, since the seller settles later | `resolve_channel()` for x402 ([batch settlement](rails/x402.md#batch-settlement-a-payment-channel-a-receipt-per-money-movement)), or `resolve_session()` for MPP ([sessions](rails/mpp.md#sessions-a-payment-channel-a-receipt-per-money-movement)). Each reads the whole channel at once | What the seller claimed (`settled`) and what came back to you (`released`). Your policies count the deposit in full until its release is recorded |

`rails.resolve()` asks each receipt's own rail, with what `provo.setup()` set up:

- each x402 network's `rpc_url`, and TON's `toncenter_api_key` and `toncenter_url`;
- Tempo's RPC, which is its public one unless you name one;
- the checkouts' clients;
- the card's issuer.

It never pays again. It raises `ValueError` for a payment channel's receipt, and there is nothing to ask a rail about a payment that waits for a person. So the example leaves both out, and closes whatever else the chain left open. In this chain that is one x402 payment whose reply was lost, which the chain shows went through:

<!-- example:chain-resolve -->
```python
import json
from pathlib import Path

from linkhash import provo

rails = provo.setup(policy=provo.NO_POLICY)  # your config: ./provo.json, or the file $PROVO_CONFIG names
saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()]

closed = {(r["railDetail"] or {}).get("resolvesReceiptId") for r in receipts}  # those resolved already
still_open = [
    r
    for r in receipts
    if r["outcome"]["status"] in ("settlement_unknown", "pending")
    and r["receiptId"] not in closed
    and not (r["railDetail"] or {}).get("channelId")  # a channel's: resolve_channel() or resolve_session()
    and r["outcome"].get("pendingReason") != "human_approval"  # waits for a person: nothing was sent
]
made = []
for r in still_open:
    new = rails.resolve(r, prev_hash=receipts[-1]["receiptHash"])  # asks the receipt's own rail
    if new is not None:  # None: the rail can't tell yet, so the open receipt stays the record; ask again later
        receipts.append(new.to_dict())
        made.append(receipts[-1]["outcome"]["status"])
        with saved.open("a") as f:
            f.write(json.dumps(receipts[-1]) + "\n")
print(len(still_open), "open, closed as", made)
```
<!-- /example:chain-resolve -->

It prints:

```text
1 open, closed as ['settled']
```

- **The new receipt** links after your newest one. It names the receipt it closes in `railDetail.resolvesReceiptId`. Close each open receipt once, from one place, since `verify` refuses a receipt resolved twice.
- **`verify` doesn't need them closed.** An open receipt is a valid receipt, so a chain with some still verifies. `report.statuses` counts them, for example `{"settled": 9, "settlement_unknown": 1}`.

## Checking receipts

Anyone with your public keys can check your receipts, in any order. The Quickstart writes your public key to `agent.pub` for you. From a stored seed, this does it:

<!-- example:pubkey -->
```python
import os

from linkhash.provo import LocalSigner, public_key_pem

public_key = LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"])).public_key()
with open("agent.pub", "w") as f:                    # share this; keep the seed secret
    f.write(public_key_pem(public_key))
```
<!-- /example:pubkey -->

Then anyone with `agent.pub` and your `receipts.jsonl` can check them. Here is the file that [the full pattern](#the-full-pattern) wrote over three payments: one paid, one whose reply was lost, and one the SDK refused. It also holds the receipt that [resolved](rails/x402.md#lost-replies-resolve) the lost one.

<!-- example:verify -->
```python
from linkhash.provo import load_public_key, verify

with open("receipts.jsonl") as f:
    receipts = f.read().splitlines()                  # JSON lines, or dicts; any order

report = verify(receipts, [load_public_key("agent.pub")])   # each agent's key; one that was replaced: [[old, new]]
print(report.ok, report.count, report.chains, report.statuses, report.error, report.broken_at)
```
<!-- /example:verify -->

It prints:

```text
True 4 1 {'settled': 2, 'settlement_unknown': 1, 'policy_blocked': 1} None None
```

`report.ok` is the answer. `count` and `chains` say how many receipts and chains it read, and `statuses` counts each status. On a failure, `error` says what's wrong and `broken_at` names the receipt. A receipt that isn't in the format fails too, such as one over 64 KiB, or one whose `attempt.attemptNo` isn't an integer from 1.

`verify` checks in two layers. It stops at the first problem, and names the receipt.

**The core** reads only PRF's own fields, so it works for any rail. It checks:

- that each receipt is whole. It must have every field PRF §3 requires, and every key PRF requires of its objects (`agent`, `intent`, `offer`, `attempt`, `outcome`, `timestamps`, each amount), `null` when unknown. `assurance` may be absent, and so may the keys of `outcome` that don't apply, such as `error`. Its schema version must be one the core knows (`prf/1.0`), and its outcome one POV allows. Each amount must be a strict decimal string (`"1"`, `"0.08"`). A key PRF doesn't name is allowed, except in `verdict`, and the core doesn't read it;
- every hash and signature;
- that every chain starts at `"genesis"`, and every link reaches a receipt in the file. A missing receipt, the first included, is a gap. Any number of chains may share an agent's name and key, as when an agent runs as many instances, each with its own chain;
- for a file that starts partway through each chain, called a window, that each chain starts where you said. Pass `continue_from` for that ([Pass only what you mean to check](#pass-only-what-you-mean-to-check));
- that no two receipts link to the same one, which would be a fork;
- the anomalies;
- that no idempotency key settled twice;
- each verdict (PRF §3.8). Its `kind` must be what its decisions combine to. A refused or asked payment must name the decision that stopped it;
- each decision token. It must check against its issuer's key and against the receipt: the same decision, agent, intent and offer, with the payment sent before the token expired. What a token proves is in [What a local policy can't guarantee](limits.md#what-a-local-policy-cant-guarantee).

Provo keeps no state, so there is no single ordered ledger. `verify` takes receipts in any order and rebuilds the chains from their links.

**Each rail's own checks** read that rail's `railDetail`, which the core never does. `verify` runs all five rails' checks unless you pass `checks=`; none needs its rail's SDK, except to check a payment channel's vouchers (`x402[evm]` for x402's, `pympp[tempo]` for MPP's).

- `X402Checks()` checks four things. A resolving receipt must point, at most once, at an earlier unresolved receipt for the same payment. `railDetail` must agree with the offer's network and payTo. Each batch-settlement voucher's signature must hold. And across every chain given, what a channel's seller claimed and what came back can't be more than was escrowed, its claimed total only rises, each request's total is above the last one shown accepted (a free request's may equal it), and each movement is recorded once.
- The other rails' checks are `MPPChecks()`, `ACPChecks()` and `UCPChecks()`, each from its rail's package, and `CardChecks()`, from `linkhash.provo.rails.card`.
- Pass `checks=[X402Checks()]` to run only some, or `checks=()` to run the core alone. `report.rail_checks` names the rails whose checks ran.

**One receipt on its own.** Sometimes someone hands you a receipt apart from its chain, such as a merchant in a dispute or an expense system. Check it with `links=False`: `provo.verify([receipt], [key], links=False)`.

It checks that the receipt is unedited and signed by the key you gave. It checks the verdict, tokens and countersignatures as for any receipt. It doesn't follow the links, so it says nothing about receipts you weren't shown.

From the command line, `provo verify` runs the core and every rail's own checks. It exits 1 when something is wrong, 2 when a check couldn't run, and 0 otherwise. When both happen, it exits 1, unless what couldn't run stopped it before the receipts were checked ([`provo verify` in detail](reference.md#provo-verify-in-detail)):

```bash
# the chain: hashes, signatures, links, each rail's rules (one --receipt-signer-key per agent; a replaced key and its successor together: OLD.pub,NEW.pub)
provo verify receipts.jsonl --receipt-signer-key agent.pub

# one receipt, or a few, shown apart from their chains: each checked on its own (says nothing of the rest)
provo verify one-receipt.jsonl --receipt-signer-key agent.pub --each

# ... and the vault's countersignatures: its identity key (hex, from the vault); says how many settled receipts carry one
provo verify receipts.jsonl --receipt-signer-key agent.pub --vault-key <the vault's key>

# ... receipts a policy engine decided: the decision keys the engine publishes, apart from the receipt keys
# (a decision the engine made must then carry its token; name a policy known not to sign with --unsigned-policy)
provo verify receipts.jsonl --receipt-signer-key agent.pub --policy-service-key engine-jwks.json

# ... and the AP2 mandates the receipts carry (AP2 mandates: what to check)
provo verify receipts.jsonl --receipt-signer-key agent.pub --mandate-issuer-keys banks.jwks

# ... and that each settled payment really moved on-chain
provo verify receipts.jsonl --receipt-signer-key agent.pub --check-on-chain eip155:84532=https://sepolia.base.org
```

`provo verify --help` explains every option, with examples.

### Many instances, and a rotated key

`verify` reads every chain at once, from an export of each instance's receipts, with every key that signed any of them.

An agent whose key was replaced gives its keys together, oldest first. Its chain carries on under the new key, and no receipt names a successor. The old key must sign nothing after the new one has.

So a chain whose newest receipt is under a replaced key fails: whoever kept the old key could have started it after the change, and no receipt shows when a chain began. Move every instance to the new key. A chain you know ended before the change passes with `--allow-chains-ending-under-replaced-keys` (`chains_ending_under_replaced_keys=True`). Two things show a chain begun under an old key even then: `--one-chain-per-key`, where each agent has one chain, and [anchors](#anchors-so-the-newest-receipts-cant-be-removed-unseen) kept where you can't change them, since receipts no anchor covers are counted as unanchored.

Here instance A rotated its key after two payments, and instance B has a chain of its own:

```bash
cat instance-*.jsonl > all.jsonl  # every instance's receipts, in any order
provo verify all.jsonl --receipt-signer-key agent-old.pub,agent-new.pub  # one agent's keys, oldest first
```

```text
receipts file: all.jsonl
receipts: 4 in 2 chains        links: intact        signatures: all valid
first:   rcpt_01a1d7719690… (2026-11-14)    last: rcpt_01a1d77196a9… (2026-11-14)
statuses: settled 4
note:    2 chains, each from genesis: one per instance of your agent is fine; one writer should have one (pass each receipt's receiptHash as the next prev_hash)
result:  OK
```

**Where the keys come from.** `verify` is handed its keys and fetches none. The keys are what the check trusts, and the check runs offline.

- **Your own signer.** For a `LocalSigner`, or a signer of your own on a KMS or an HSM, `signer.public_key()` is the key in use now. [Checking receipts](#checking-receipts) writes it to `agent.pub`.
  - Before you replace a key, save its public half.
  - Keep the files in the order they were used, such as `agent-old.pub` then `agent-new.pub`. Nothing else records that order.
  - The files are public, so keep them with the receipts.
- **A policy engine's decision keys.** Save the key list the engine publishes, as it is, for example as `engine-jwks.json`.
  - It lists every key the engine signed decision tokens with. A retired key carries when it was retired (`retiredAt`). A key that leaked carries when it may have been taken (`leakedFrom`).
  - A retired key's tokens check only when they were issued before its retirement and last no longer than 300 s. A leaked key's tokens never check.
  - So save the list again after the engine replaces a key. A single key as PEM has no history, so it is treated as an active key.
- **A policy service that keeps your agents' keys.** Ask it for the list, in order. When it gives each key as 64 hex characters, read one with `Ed25519PublicKey.from_public_bytes(bytes.fromhex(key))`. Save them as files once, and later checks need no service.

With only the new key, the receipts the old one signed fail, and it exits 1: `result:  BROKEN at rcpt_01a1d7719690… (line 1): no public key given for 'ed25519:5647…'`.

**What was paid.** `provo ledger` lists each receipt's time, ID, status, amount and payee, then the total spent per currency. `--json` prints the receipts themselves. `--last 7d`, `24h` or `90m` shows only the recent ones. It checks nothing, so run `provo verify` first:

```bash
provo ledger all.jsonl --last 7d
```

```text
2026-11-14T02:49:54.015Z  rcpt_01a1d7719690…  settled            0.01 USDC              api.example.com
2026-11-14T02:49:54.028Z  rcpt_01a1d77196a0…  settled            0.01 USDC              api.example.com
2026-11-14T02:49:54.036Z  rcpt_01a1d77196a5…  settled            0.01 USDC              api.example.com
2026-11-14T02:49:54.045Z  rcpt_01a1d77196a9…  settled            0.01 USDC              api.example.com
4 receipts · spent 0.04 USDC · failed 0
```

### Checking against the chain itself

The checks above prove what the agent *recorded*. On EVM networks, Solana and TON you can also check what the chain *did*. For each `settled` receipt that names its transfer, the check asks whether its transaction (`railReference`) succeeded, and moved the receipt's amount of its token from its payer to its payee. This catches a receipt that claims a payment that never happened, or a different one.

- **The call.** `provo.check_on_chain(receipts, rpc={"eip155:84532": "https://sepolia.base.org"})` returns an `OnChainReport`. It has `confirmed`, `mismatched` as (receipt, reason) pairs, and `unchecked` as (receipt, why) pairs. `unanswered` has the ids of the receipts whose node didn't answer, an open payment's among them: ask about them again later. From the command line, use `provo verify --check-on-chain`, shown above.
- **Progress, for a display.** A check can take a while, since a wallet scan reads the chain window by window. `progress=` takes a function, which is called with a dict:
  - as each settled receipt's result is known: `{"receiptId", "result": "confirmed" | "mismatched" | "unchecked", "why"}`;
  - around each wallet's scan: `{"wallet", "result": "scanning"}`, then `"scanned"` with how many transfers were `unrecognized`, or `"unscanned"` with why.

  The report is the same without it.
- **Which receipts, and how each chain is asked:**

  | Network | `rpc` entry | What the chain must show |
  |---|---|---|
  | EVM: x402 on `eip155:*`, MPP on Tempo (`tempo:*`) | its JSON-RPC URL, e.g. `"eip155:84532": "https://sepolia.base.org"` | the transaction succeeded, and the token's `Transfer` event moved the amount from the payer to the payee |
  | Solana: x402 on `solana:*` | its JSON-RPC URL, e.g. `"solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1": "https://api.devnet.solana.com"` | the transaction succeeded, and the token's balances moved by exactly the amount: out of the payer, into the payee |
  | TON: x402 on `tvm:*` | toncenter's v3 API, e.g. `"tvm:-3": "https://testnet.toncenter.com/api/v3"`; pass `toncenter_api_key=` (the CLI reads `$TONCENTER_API_KEY`) to avoid its rate limit | the payer's transaction (`railReference`) wasn't aborted, and in the same trace the payer sent exactly the amount of the token to the payee |

  It checks the payer whenever the receipt names one. That is every x402 receipt, and the MPP receipts whose credential names its payer, as Tempo's does.

  A UCP checkout paid with a signed x402 authorization, through a crypto handler, is checked too. UCP reports no transaction, so the checker first finds it by the authorization's payer and nonce. It reads EIP-3009's `AuthorizationUsed` event, or Permit2's nonce bitmap and `Transfer`, as `resolve()` does for a lost x402 payment. That search needs the x402 SDK's EVM extras.
- **What's left unchecked:**
  - receipts on other rails, since Stripe-backed ACP, UCP and cards need a secret key to look up;
  - a payment channel's settled receipts, since the seller's claim is no transfer from the payer;
  - receipts on networks you gave no RPC for;
  - receipts whose node didn't answer.

  Unchecked isn't failed, so read the list. `provo verify` exits 2 when a node you gave didn't answer about a receipt. The other unchecked receipts don't change its exit code.
- **A transaction the node doesn't know is asked for again** before it's called missing (`no transaction …`). It is asked up to three more times, 1, 2 and 4 seconds apart. A public RPC is often several nodes behind one URL, not all in sync, so a newly settled transaction may not have reached the node you asked yet.
- **An open receipt's transfer is flagged** as unrecognized, as described below, until it's resolved, unless the receipt already names its transaction. A lost reply's doesn't: the resolving receipt does.
- **As one of `verify`'s layers.** `verify(receipts, keys, checks=[…, OnChainChecks(rpc={…})])` stops at the first receipt the chain doesn't back.
- **Unrecognized transfers are flags, not findings.** The check also lists the outgoing transfers of each wallet that paid, or may have paid, a receipt you give, in the receipts' tokens, over the span those receipts cover, from first to last with a margin. It flags any transfer that no receipt names. Provo can't tell you why a transfer has no receipt. It may be:
  - a payment made outside Provo, by other code, a script or a person;
  - a payment interrupted before its receipt was written, because the process stopped before its block ended. This is the crash gap ([Managing your chain](#managing-your-chain));
  - the wallet's owner moving funds.

  So it lists them, and leaves the explaining to you. Flags never fail verification.
  - They're most useful when the wallet is the agent's alone. A wallet shared with other uses shows those too.
  - `scan_wallets=False` turns this off.
  - Payments by card or through a Stripe checkout can't be listed this way. Their history is visible only with the account's own Stripe key.
- **It is opt-in, and the cost follows what you pass.** `verify` stays offline unless you pass RPC endpoints.
  - Each settled receipt costs one or two lookups.
  - Listing a wallet's transfers costs more. On EVM it reads `Transfer` events one block window at a time, and public nodes cap the window. Base Sepolia's cap is 100 blocks, about 3 minutes.
  - So pass only the receipts you mean to check ([below](#pass-only-what-you-mean-to-check)), and use your own RPC, or a toncenter key, for long spans.

### Anchors: so the newest receipts can't be removed unseen

A chain shows a receipt removed from its middle, since the next one links to a hash that's gone. It can't show receipts removed from its **end**. What's left is a shorter chain that still verifies. Anchors close that gap for everything they cover.

An **anchor** closes a window of a chain, which is the receipts since the last anchor.

- It holds one hash over all of them, a Merkle root.
- It links to the anchor before it.
- It is signed with the receipt key that signed the window's last receipt. That matters when the key was replaced in between.

Make an anchor whenever you choose, such as each day, every thousand receipts, or when a file is rotated. Keep it beside the receipts:

<!-- example:anchors -->
```python
import json
from pathlib import Path

from linkhash import provo
from linkhash.provo import LocalSigner

signer = LocalSigner(bytes(range(32)))  # your receipt key
receipts = [json.loads(line) for line in Path("receipts.jsonl").read_text().splitlines()]
kept = Path("anchors.jsonl")
anchors = [json.loads(line) for line in kept.read_text().splitlines()] if kept.exists() else []

covered = sum(a["window"]["count"] for a in anchors)  # one chain here: its receipts in order
if receipts[covered:]:
    closing = provo.anchor(receipts[covered:], signer, prev=anchors[-1] if anchors else None)
    anchors.append(closing)
    kept.write_text("".join(json.dumps(a) + "\n" for a in anchors))

report = provo.verify(receipts, [signer.public_key()], anchors=anchors)
print(report.ok, report.anchors, report.anchored, report.unanchored)
```
<!-- /example:anchors -->

It prints:

```text
True 1 4 0
```

One anchor, covering all four receipts, with none left uncovered. Run it again after more payments and it adds a second anchor for the new ones.

- **What a pass means, with anchors given.** Every anchor is unedited, signed with the key that signed its window's last receipt, and linked to the one before it. Each window's receipts are all there, in order, under its root, and no receipt is covered twice. Remove or change a receipt an anchor covers, the newest included, and `verify` fails. It checks the receipts first, so a changed receipt, or a gap in the middle, is named by a receipt. Receipts gone from the end are named by the anchor that covered them.
- **What isn't covered.** Receipts after the newest anchor aren't covered. `report.unanchored`, and the command line's `anchors:` line, say how many, every time. Anchor more often to keep that number small.
- **Who it holds against.** An anchor holds against anyone but the key's holder. It is signed with your own receipt key, so whoever holds that key could remove receipts and sign new anchors to match. Anchors bind you too once they're somewhere you can't change, such as sent to whoever audits you, or published where nothing can be replaced.
- **One receipt, shown to be in the chain.** `linkhash.core.prove_inclusion(window, anchor, receipt_id)` gives a short proof, about log2 of the window's size in hashes. `linkhash.core.included(receipt, proof, anchor, keys)` checks it. The checker needs only that receipt, the proof, the anchor and your public key.
- **A vault's countersignature.** A service that keeps your receipts may have a vault countersign each anchor. (LinkHash's hosted services aren't open yet: [join the waitlist](https://www.linkhash.ai/#join).) That is a second party's signature that it saw the anchor, right after the one before. Whoever holds the receipt key can't make it.
  - It comes with the anchor, in `countersignatures`.
  - Give `verify` the vault's key, as `vaults=` or `--vault-key`, and it checks each one. It says how many receipts the countersigned anchors cover, in `report.witnessed` and the `witnessed:` line.
  - It needs no chain.
- **Since your last check.** To check only the newer receipts and anchors, pass `continue_from` two values. One is the hash of the last receipt your newest checked anchor covered. The other is that anchor's `root`. On the command line, give `--continue-from` twice. The anchors then carry on from it.
- **Each chain has its own anchors.** A chain's first anchor starts at its first receipt, and each next one starts right after the last. From the command line, run `provo verify receipts.jsonl --receipt-signer-key agent.pub --anchors anchors.jsonl`.

### Publications: so nobody, you included, can rewrite it

An anchor is signed with your own receipt key, so it holds against everyone but whoever holds that key. A **publication** closes that gap.

A publishing service takes the newest anchor of each chain it serves, and hashes them all into one **top hash**. It writes that hash to a public chain, in one transaction, from an address it uses for nothing else. Once it is written, nobody can change a chain up to its published anchor without it showing. That holds for the service, and for the key's holder.

Provo checks publications. It doesn't write them: a publishing service does. LinkHash's pay API, which isn't open yet, will be one. [Join the waitlist](https://www.linkhash.ai/#join) and we'll notify you when it's ready.

The service gives you one **publication record** for each publication. The record carries your chain's proof that its anchor is under that publication's top hash. The proof shows nothing of any other chain. Keep the records beside the anchors, one JSON object per line.

There are two checks, and a publication counts only when both pass:

- **Against your anchors, offline.** Call `verify(receipts, keys, anchors=anchors, publications=records)`.
  - The records must run on by position, with none missing, each naming the top hash of the one before.
  - Each proof must put one of the anchors you gave under its record's top hash.
  - `report.publications` says how many records hold.
- **Against the medium.** `provo.check_written(records, publisher, rpc_url)` asks that chain's node about each record's transaction. It must be there, in a block, sent from the publisher's address, and carry exactly the record's top hash and the one before it.
  - It also asks how many transactions the address has sent. More than you were shown means a publication is being withheld.
  - It returns `ok`, `error`, `unread`, `broken_at`, `count` and `newest_at`. `unread` is true when the node couldn't be read, so nothing is known to be wrong. `newest_at` is the newest publication's block time, as the chain says it.

**An example to check yourself.** [`examples/published/`](../examples/published/) holds what a publishing service gives one chain. It has six receipts, their three anchors, two publication records and the receipt key's public half.

It is made up. The wallets, the publisher's address and the transactions are on no chain. So it checks against its anchors, and shows the form of what a chain would hold:

| | Publication 1 | Publication 2 |
|---|---|---|
| Covers | the first anchor (2 receipts) | the third anchor (all 6 receipts) |
| Written by | `0x3333333333333333333333333333333333333333` | the same address, its next transaction |
| Transaction | `0x88014cc1a5af9482fc2fe96889e46b7108873ee41492344bb6bda0ac2f2d136b` | `0xc448cb22f09135d9a62caa6d5d555e8020f3b12dfa2cb295dca894d1e9828b6c` |
| Published at, as the record says | 2026-11-28T10:15:04Z | 2026-11-28T10:24:43Z |
| Its 68 bytes | `LHP1`, top hash `sha256:23d9…6824`, then 32 zero bytes (the first) | `LHP1`, top hash `sha256:0c8b…0601`, then publication 1's top hash |

What an explorer would show as each transaction's input data is those 68 bytes in hex. Read them as 4 bytes, then 32, then 32:

```text
publication 1, as written:
0x4c48503123d985aa2f2c5adce010a0d9c2ac5aeb5e788f615b5c898133cacbce893c68240000000000000000000000000000000000000000000000000000000000000000

  4c485031                                                           the tag: the letters LHP1
  23d985aa2f2c5adce010a0d9c2ac5aeb5e788f615b5c898133cacbce893c6824   its top hash (the record's "top", without "sha256:")
  0000000000000000000000000000000000000000000000000000000000000000   the top hash before it: zeros, there is none

publication 2, as written:
0x4c4850310c8b5f67298ddbb6c8e91d5d79fb1fb5a29e83abf71c6d3a813ea0531307060123d985aa2f2c5adce010a0d9c2ac5aeb5e788f615b5c898133cacbce893c6824

  4c485031                                                           the tag
  0c8b5f67298ddbb6c8e91d5d79fb1fb5a29e83abf71c6d3a813ea05313070601   its top hash
  23d985aa2f2c5adce010a0d9c2ac5aeb5e788f615b5c898133cacbce893c6824   the top hash before it: publication 1's
```

The transaction goes from the publisher's address to itself, and moves no value. That is everything on the chain: a tag and two hashes. No receipt, amount, name or key is there. The top hash can't be worked back to any of them, since each entry under it is mixed with 32 random bytes.

From the command line, in that folder:

```bash
# against the anchors only: the output says the medium was not read
provo verify receipts.jsonl --receipt-signer-key agent.pub --one-chain-per-key \
    --anchors anchors.jsonl --publications publications.jsonl
```

```text
receipts file: receipts.jsonl
receipts: 6 in 1 chain        links: intact        signatures: all valid
first:   rcpt_01a221a6b0e27e949681a1d18c692aac (2026-11-28)    last: rcpt_01a221af89cc7b89bab600f3d94fc76e (2026-11-28)
statuses: settled 6
anchors: 3 hold, covering 6 receipts; 0 after the newest anchor aren't covered
published: 2 publications hold, covering 6 receipts; 0 receipts not yet published
result:  OK
on chain:  not read: the publications were checked against the anchors only, not that they were written anywhere (add --publisher and --publications-node)
```

```bash
# ... and against the medium: the publisher's address, and a node of the chain the records name
provo verify receipts.jsonl --receipt-signer-key agent.pub --one-chain-per-key \
    --anchors anchors.jsonl --publications publications.jsonl \
    --publisher 0x3333333333333333333333333333333333333333 --publications-node https://sepolia.base.org
```

With records a service really wrote, and its address:

```text
published: 2 publications hold, covering 6 receipts; 0 receipts not yet published
result:  OK
on chain:  2 of 2 found at eip155:84532 from 0x3333333333333333333333333333333333333333; newest at 2026-11-28T10:24:43Z
```

Leave the second record out, as someone hiding the newest publication would, and the chain gives it away. The address has sent two transactions, and only one was shown.

```text
published: 1 publication holds, covering 2 receipts; 4 receipts not yet published
on chain:  BROKEN: the address has written 2 publications, 1 was given (1 of 1 found)
```

- **`--publications-node` reads the publications only.** `--check-on-chain NETWORK=RPC_URL` also works for them, and asks about each receipt's own payment as well ([Checking against the chain itself](#checking-against-the-chain-itself)). The example's payments are made up, so there is no payment on any chain for it to find.
- **The example is on no chain.** With its records, the first command passes, and the second says the transactions aren't found. The outputs above are what records a service really wrote give. A test chain can also be reset, with the same result.
- **What "unpublished" means.** A receipt is published when its chain's newest published anchor covers it, or an anchor before that one does. Every other receipt is unpublished. Those are the receipts after the newest anchor, and those under an anchor no publication has reached yet.
  - `report.unpublished`, and the `published:` line, say how many, every time.
  - Nothing is wrong with them. They are held by your key alone until the next publication.
- **Where the publisher's address comes from.** It doesn't come from the records. A record's `from` is only what the writer says, and someone rewriting history would write a new run from a new address.
  - Get the address from somewhere the writer can't quietly change, such as a contract, a page you saved when you started, or the auditor's own files. Give it yourself.
  - `check_written` refuses records that name another address.
- **Without `--publisher`, nothing is read from the medium.** The offline check shows the records agree with your anchors and with each other. It can't show that a top hash was ever written, or that there isn't a newer one. The output says so on its `on chain:` line.
- **The time is the medium's.** A record's `publishedAt` is what the service saw, and isn't trusted. `newest_at` is read from the block.
- **Which chains can be read.** The service's customer chooses where publications are written, and each record names it in `medium`. For example, `eip155:84532` is Base Sepolia.
  - `check_written` reads any EVM chain (`eip155:<chain id>`), given that chain's node.
  - For any other kind of chain, it says it can't read it. That is a failure, not a pass.
  - One run of records names one medium and one address.
- **The node is trusted**, as with `--check-on-chain` for payments. Use one you run, or more than one.
- **One chain's records at a time.** A record carries one chain's proof, so check each chain with its own receipts, anchors and records.
- **Since your last check.** Keep the newest publication's `top`. Pass it in `continue_from`, or `--continue-from`, beside the receipt hash and the anchor root. The records given then carry on from it. `check_written` takes such later records too, and still catches any written after them.

### What `verify` trusts

`verify` checks the math on what you give it: the receipts, the public keys, the hashes, the mandate issuers' keys and the nodes. Choosing those is yours, and `verify` trusts them. This is what a pass means:

| You gave | A pass means |
|---|---|
| every chain's whole history (the default) | Every receipt is unedited and signed by a key you gave, and none is missing before each chain's newest one given, back to its first. Receipts gone from the end don't show without anchors. This holds for any number of chains, from several agents or from many instances of one, such as an export of the database they share |
| `--one-chain-per-key` (`one_chain_per_key=True`) | Also, no agent has a second chain under any of its keys, so no whole chain was left out from under a key you gave. Use it where each agent has one chain. Leave it off where an agent runs as several instances, each with its own |
| `--anchors` (`anchors=`) | Also, every window an anchor covers has all its receipts, the newest included. Receipts after the newest anchor aren't covered, and the output says how many ([Anchors](#anchors-so-the-newest-receipts-cant-be-removed-unseen)) |
| windows, each chain's receipts since your last check, with `--continue-from <hash>` once per chain. The hash is the newest receipt you checked last time in that chain | Each window is consistent, nothing is missing inside it, and it continues exactly from one of those hashes. A chain that starts at `genesis` is refused, unless you also give `--continue-from genesis` to allow new chains |
| `--vault-key` (`vaults=`) | Also, every countersignature a receipt or an anchor carries is one of those vaults'. For a vault whose key was replaced, see the list below. Give each key once. Countersignatures are kept outside the hashes, so one removed doesn't show. The output counts what is there |
| `--publications` (`publications=`), with `--anchors` | Also, the publication records run on with none missing, and each proof puts one of your anchors under its record's top hash. By itself, this says nothing of whether those top hashes were written anywhere ([Publications](#publications-so-nobody-you-included-can-rewrite-it)) |
| `--publisher`, with `--publications` and that chain's node (`--publications-node`, or `--check-on-chain` for their medium). In code, `provo.check_written()` | Also, the node you named says each publication was written from the address you gave, as its record says, and that the address has written no others |
| `--check-on-chain` | The nodes you named say each settled transaction they were asked about moved what its receipt says. The output counts the receipts it couldn't check. Transfers no receipt names are listed for you |

**A vault whose key was replaced.** Give `--vault-key` a JSON file of the vault's key history, as the vault's operator publishes it.

- A retired key's countersignatures check only when something else dates what they answer before the key's retirement. For a key that leaked, the date must be before `leakedFrom` too.
- Only a policy service's decision token, checked against `--policy-service-key`, can date them. The agent's own word dates nothing.
- So such a countersignature on a receipt with only local decisions, or on an anchor, isn't counted. It doesn't fail the chain, and an `uncounted:` line says why. In code, it is in `Report.uncounted`.
- Why not fail it: anyone can strip a countersignature from a receipt, so failing one adds no safety. And a vault's routine key rotation must leave honest chains whole.
- A revoked key's countersignatures never check.

### Pass only what you mean to check

Provo keeps no state, so deciding which receipts to check is yours. A chain's whole history is slow to check every time, above all with `--check-on-chain` on public EVM nodes.

So check a window: the receipts since your last check. Give it the hash of the newest receipt you checked then, as `continue_from=` in `verify`:

```bash
provo verify since-last-check.jsonl --receipt-signer-key agent.pub --continue-from sha256:1d9c…
```

- Keep those hashes between runs, one per chain: they're what links one check to the next.
- A window that starts anywhere else, or a receipt dropped inside one, is a gap. `verify` never guesses which chain is which from names, since many instances of one agent may share its name and key.
- Within a window, a receipt that resolves one from before the window can't be checked against it.
- A mandate's spending covers the window only. For a budget check, pass every receipt since the mandate was issued.

## Money that came back: refunds and disputes

Provo records only payments that go through it. Refunds, chargebacks and disputes don't:

- A merchant refunds through its own processor.
- A card network decides a dispute.
- On x402 and MPP, a transfer isn't refunded through the rail at all.

So Provo writes no receipt for them. Your chain records what was paid, and nothing in it changes when money comes back.

A payment channel's unused deposit is different. It comes back through the channel itself, so it does get a receipt, `released`, from `resolve_channel()` or `resolve_session()` ([Payment channels](channels.md)).

**Looking them up.** `provo.check_refunds(receipts, …)` asks each settled payment's rail what came back on it. It asks by the payment's own id, through what the rail's SDK or protocol exposes. It's read-only, and returns a `RefundReport`:

- `found` lists each `MoneyBack`. A `MoneyBack` has:
  - `receipt_id`, the receipt it's on, and the `rail`;
  - `kind`: `refund`, `dispute`, `return`, `credit`, or the rail's own word;
  - `reference` and `status`, the rail's id and status for it;
  - the `amount`;
  - `final`, whether the money came back for good;
  - `via`, where it was read, such as the issuer, the order or a webhook.
- `unchecked` lists each receipt it couldn't ask, and why.

For a display, `progress=` takes a function. It is called with a dict after each settled receipt is looked up:

- `{"receiptId", "result": "checked", "found": [MoneyBack, …]}`, where an empty list means nothing came back;
- or `{"receiptId", "result": "unchecked", "why"}`.

The report is the same without it.

| Rail | Pass | What it reads |
|---|---|---|
| Card | `stripe_client=…`, `lithic_client=…` | The issuer, by the authorization. On Stripe, its refund transactions and Issuing disputes. On Lithic, its `RETURN` transactions and disputes. A won dispute is final. An open or lost one isn't |
| UCP | `ucp_http=…` (an `httpx.Client`) | The business's order, through UCP's Get Order (`GET /orders/{id}`), and its `adjustments`. UCP's totals are signed, so money back to the buyer is negative |
| ACP | `acp_orders={order_id: order}` | ACP has no call to read an order. The merchant sends the whole order in its order webhook (`order_create`, `order_update`). Pass the orders you received, and their `adjustments` are read |
| x402, MPP | — | Nothing is exposed, so they are listed in `unchecked` |

Store credit, an adjustment of type `credit`, is listed. It isn't money back to the payer, so it's never `final`.

After the card refund in [Cards](rails/cards.md), `check_refunds` finds it, and says which receipts it couldn't ask about:

<!-- example:rails-check-refunds -->
```python
import json
import os
from pathlib import Path

from stripe import StripeClient

from linkhash import provo

receipts = [json.loads(line) for line in Path("receipts.jsonl").read_text().splitlines()]
report = provo.check_refunds(receipts, stripe_client=StripeClient(os.environ["STRIPE_TEST_KEY"]))  # read-only
for m in report.found:
    print(m.rail, m.kind, m.amount, "for good" if m.final else "not final yet")
print("not asked:", sorted({why.split(":")[0] for _, why in report.unchecked}))  # each why starts with its rail
print(list(report.credits().values()))  # {receiptId: Money}, for policy(credits=) and mandate(credits=)
```
<!-- /example:rails-check-refunds -->

It prints:

```text
card refund {'amount': '0.01', 'currency': 'USD'} for good
not asked: ['acp', 'mpp', 'ucp', 'x402']
[{'amount': '0.01', 'currency': 'USD'}]
```

The receipts it didn't ask about are the chain's x402 and MPP payments, which expose nothing, and its checkouts, since this call passed no `ucp_http` or `acp_orders`. Each entry in `report.unchecked` is `(receiptId, why)`, and each why starts with its rail, as in `mpp: the rail exposes no refunds`.

**Who can do what:**

| Action | Who | Provo |
|---|---|---|
| Refund a payment | Only the merchant or seller, through its own processor. No API lets the paying side make one. Stripe's and Lithic's refund calls for cards are test-mode simulations of a merchant | Doesn't make refunds. Looks them up |
| Open a dispute (chargeback) | The card's issuer, for its cardholder. You open one with the issuer's SDK, through the same client you attach. On Stripe, call `issuing.disputes.create`, then `issuing.disputes.submit`. On Lithic, call `disputes.create` | Doesn't open disputes, and records nothing when you do, since opening one moves no money |
| Decide a dispute, and move its money | The card network and the issuer. The issuer may give a provisional credit while the dispute is open. The money comes back if it's won, and the credit is taken back if it's lost | Looks up the dispute's status, and whether money came back for good (`final`) |

**Testing disputes.** Neither Stripe's test mode nor Lithic's sandbox documents a way to decide a dispute. So the lookup of won and lost disputes can't be tried against either, and Provo's own tests of it run against stand-ins only.

**Giving it back to your limits.** What came back for good is `report.credits()`, a dict of `{receiptId: Money}`. Pass it as `credits=` to these, and each counts every payment net of what came back:

- `policy()` ([What it counts: your receipts](limits.md#what-it-counts-your-receipts));
- `mandate()` and `check_chain()` ([What to check, and what Provo can't](mandates.md#what-to-check-and-what-provo-cant)).

Without it, they count what the receipts say was paid.
