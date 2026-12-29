# Payment channels: many requests, one deposit

A payment channel pays many small requests from one deposit:

1. The agent locks the deposit in escrow, an on-chain contract that holds it for both sides.
2. Each request then pays by voucher. A voucher is a signed running total, which the seller may claim from the escrow later.
3. The seller settles. One settlement covers many vouchers.
4. What the channel didn't use comes back to the agent.

Two rails have one, and `pay()` pays through both:

- **x402's batch settlement:** the x402 SDK's `batch-settlement` scheme, on EVM chains ([Batch settlement](rails/x402.md#batch-settlement-a-payment-channel-a-receipt-per-money-movement)).
- **MPP's sessions:** pympp's session manager, on Tempo ([Sessions](rails/mpp.md#sessions-a-payment-channel-a-receipt-per-money-movement)).

Each rail's page has its channel's building blocks and what to know about its provider. This page covers what the two share: setting both up from one config, paying through them, and the receipts they make.

## Set up both from one config

A channel spans many calls, so it's yours to hold. The config sets it up ([The config: `provo.setup()`](getting-started.md#the-config-provosetup)). This config has the two rails' channels and nothing else, so it needs only x402's SDK and pympp ([Install](getting-started.md#install)):

<!-- config:channels.json -->
```json
{
  "agent": {"name": "trip-agent", "receipt_signing_key": "keys/agent.seed"},
  "x402": {
    "max_amount_per_payment": "$1",
    "networks": [{"network": "eip155:84532", "payer_key": "keys/evm.key", "batch_settlement": {}}]
  },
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

**x402.** A network's `batch_settlement` makes the x402 SDK's batch-settlement scheme once, and registers it on every x402 client the rails make. So each `pay()` and `apay()` carries on in one channel, with its running total held in the scheme. That is when the seller's 402 lists `batch-settlement` before `exact`: the SDK takes the first offer it can pay. `rails.batch_settlement[network]` is that scheme, and its own `refund(url)` closes a channel.

`{}` takes the SDK's defaults. The options are:

- `deposit_multiplier`: the deposit, in requests' worth, when the seller names no minimum. It must be 3 or more, and is 5 when unset. It also sets the most a deposit can be: the SDK's cap per payment times it, which is 5 USD at the defaults.
- `channel_salt`: which channel, as 32 bytes in hex. With the SDK's default, one payer and seller get the same channel every time.
- `storage_folder`: a folder where the scheme keeps each channel's running total, so a restarted agent carries on. Without it, the total is kept in memory.

How the scheme sizes each deposit is on x402's page ([Batch settlement: what to know](rails/x402.md#batch-settlement-a-payment-channel-a-receipt-per-money-movement)).

**MPP.** `rails.session()` makes pympp's session manager, with the Tempo method's key, chain and RPC, under the config's agent name. Its `session` setting caps it:

- `max_deposit`: the most it locks up in escrow;
- `top_up_amount`: what each later deposit adds.

Pass pympp's own options to `rails.session(…)` to change them for one session. How pympp sizes each deposit is on MPP's page ([Tempo sessions: what to know](rails/mpp.md#sessions-a-payment-channel-a-receipt-per-money-movement)).

## Pay through them

This example makes three requests through each channel, closes each channel, then reads it back from its chain:

<!-- example:basics-channels -->
```python
import asyncio
import json
from pathlib import Path

from linkhash import provo
from linkhash.provo.rails import mpp, x402

rails = provo.setup("channels.json", policy=provo.NO_POLICY)  # the config above: batch settlement on Base Sepolia, a session on Tempo's testnet

saved = Path("channel-receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []

def keep(new):  # a channel's first request makes two receipts: its deposit's, then its own
    with saved.open("a") as f:
        for r in new:
            receipts.append(r.to_dict())
            f.write(json.dumps(receipts[-1]) + "\n")

def this_payment():
    return {
        "idempotency_key": f"route-{len(receipts) + 1}",
        "prev_hash": receipts[-1]["receiptHash"] if receipts else None,
    }

# x402: the seller offers batch settlement, so each request pays by voucher, from one deposit
for _ in range(3):
    keep(provo.pay("https://routes.example/optimize", rails=rails, **this_payment()).receipts)
rails.batch_settlement["eip155:84532"].refund("https://routes.example/optimize")  # the SDK's own close: no block
base = x402.X402Config(rpc={"eip155:84532": "https://sepolia.base.org"})
keep(x402.resolve_channel(receipts, prev_hash=receipts[-1]["receiptHash"], signer=rails.signer, config=base))

async def route():  # MPP: a session from the config's Tempo method, made in this event loop
    async with rails.session() as session:
        for _ in range(3):
            keep((await provo.apay("https://optimizer.example/session", rails=[session], **this_payment())).receipts)
        await session.close()  # pympp's own close: no block

asyncio.run(route())
tempo = mpp.MPPConfig(rpc={42431: "https://rpc.moderato.tempo.xyz"})
keep(mpp.resolve_session(receipts, prev_hash=receipts[-1]["receiptHash"], signer=rails.signer, config=tempo))
for channel in (receipts[-12:-6], receipts[-6:]):  # x402's channel, then the MPP session
    print(channel[0]["railDetail"]["rail"], *[r["outcome"]["status"] for r in channel])
print("verified:", provo.verify(receipts, [rails.signer.public_key()]).ok)
```
<!-- /example:basics-channels -->

It prints:

```text
x402 escrowed pending pending pending settled released
mpp escrowed pending pending pending settled released
verified: True
```

- **Each call's receipts are `p.receipts`,** oldest first. There are two when the request made a deposit: the deposit's, then the request's own. Otherwise there is one. Save them all, in order.
- **The agent's name is the config's.** That holds on a session from `rails.session()`, as on every client the rails make, so `apay(url, rails=[session], …)` needs no `agent_name`.
- **The closes are the SDKs' own:** the x402 scheme's `refund(url)` and the session's `close()`. They need no `payment()` block, and make no receipt. What the escrow did is on-chain, and the next item reads it.
- **`resolve_channel()` (x402) and `resolve_session()` (MPP) read what the escrow did** from the chain. They return it as receipts, linked after your newest.
  - They're yours to call, like `resolve()`. Provo reads the chain only when you ask, and they never pay.
  - Call them after a close. On a long channel, also call them from time to time, since the seller may settle on its own.
  - They also record a deposit whose reply was lost, once the chain shows it.
  - They need your receipts, all of them or each channel's. They return nothing new when nothing has happened.

## A channel by its id, from any process

A payment can name its channel instead. `channel="new"` opens one with the seller, and the payment gives its id as `p.channel`. That id pays through the channel again, from this process or another. Both rails work alike, with rails from `setup()`:

- **`pay(url, rails=rails, channel="new", …)`** opens a channel on the first rail, in the config's order, that the seller's 402 offers one on. That is x402's batch settlement on a network with `batch_settlement`, or an MPP session, on the chain the seller names, when a Tempo method there has a `session`. Its receipts are the ones above: the deposit's, then the request's.
- **`pay(url, rails=rails, channel=p.channel, …)`**, or `apay`, pays by voucher alone. A channel named by its id is never topped up.
  - A payment it holds too little for raises `ChannelRefused` before anything is signed. Its `failed` receipt says what's left.
  - A channel that is closed, unknown here, or another seller's raises `ChannelRefused` too. It makes no receipt, since the seller isn't asked.
  - Open a new channel for more.
- **With LinkHash's hosted vault, after a restart.** The vault isn't open yet: [join the waitlist](https://www.linkhash.ai/#join) and we'll notify you when it's ready. A channel named by its id needs nothing more, if its store outlives the process (`setup(channels=…)`, below): Provo gives the vault the deposit's receipt from the store. An open channel your client finds again without an id, such as an x402 one read from the chain, needs `vault.remember_channel(deposit_receipt)` first, or its payments are refused.
- **`rails.close_channel(id)`**, or `await rails.aclose_channel(id)`, closes the channel at the seller, from any process. On x402 that is the cooperative refund, when something is left to give back; on MPP, the session's close. From then on it pays nothing. `resolve_channel()` and `resolve_session()` read what came back, as above.
- **Where channels are kept.** `setup(channels=…)` takes a store that processes share, so a channel opened in one process can be paid through in another. The store has three methods:
  - `get(id)`;
  - `put(id, record)`, where a record is text;
  - `holding(id)`, a context manager held while one payment goes through the channel. It is held across every process that shares the store, so the running total moves on one voucher at a time.

  Without a store, channels are kept in this process's memory (`MemoryChannels`). Given a store, x402 pays batch settlement through named channels only. `rails.batch_settlement` is then empty, and a payment that names no channel pays with x402's `exact` scheme.

## The receipts: one per money movement

The two rails print the same on purpose. Each channel makes one receipt per money movement, in the same order, as the outcome vocabulary (POV §5.5) defines:

| What happens | Receipt | When |
|---|---|---|
| The deposit moves into escrow (the first one, each top-up) | `escrowed`, at what it moves | in the `payment()` block that made it |
| A paid request: the seller takes its voucher (a running total it may claim) | `pending` (`counterparty`), with the voucher in `railDetail` (`channelId`, `cumulativeAmount`, `voucherSignature`) | in its block, after the deposit's when the request made one |
| The seller settles from escrow, one settlement covering many vouchers | `settled`, resolving the requests its running total covers | when you call `resolve_channel()` (x402) or `resolve_session()` (MPP) |
| The rest comes back (a refund or a close, or a withdrawal) | `released` | the same |

Until the seller settles, the requests stay `pending`, and `provo ledger` counts the deposit as held in escrow, not spent.

## What both rails share

- **What's decided is the deposit,** at the amount it moves, by your policies, on both rails ([Your own limits](limits.md)). A voucher spends a deposit that was decided, and isn't decided again. A mandate doesn't apply to channels ([Everywhere else, your policy decides](mandates.md#everywhere-else-your-policy-decides)).
- **A channel belongs to one writer.** A voucher carries the channel's running total, which the SDK keeps on your client. So one instance of your agent pays through it, on one chain of receipts. A channel named by its id, in a store that processes share, may be paid through by several of them, one voucher at a time ([above](#a-channel-by-its-id-from-any-process)).
- **One request at a time goes through a channel.** With channels you don't name by id, instances, tasks or threads that pay at once need a channel each: a `channel_salt` each on x402, a session each on MPP. Otherwise:
  - **On x402,** the SDK moves a channel's running total on only when the seller answers. So payments made at once through one channel each sign the same total, and the seller keeps one of them. Linked onto one chain as they're saved, the receipts show it: `X402Checks` flags a request at the same total as one already accepted.
  - **On MPP,** pympp refuses a second request in flight on one session, before anything is paid, so that request has no receipt. Through `apay()`, that call's `p.error` is pympp's `RuntimeError`, and `p.receipts` is empty.
- **Each rail's checks cover its channels too.** `verify` runs `X402Checks()` and `MPPChecks()` by default. They check that each voucher is signed, for its running total, by the channel's signer. That takes the rail's SDK (`x402[evm]`, `pympp[tempo]`): without it, `verify()` raises `ImportError`, and `provo verify` exits 2. Across all the receipt chains you give `verify` at once, they also check that:
  - a channel pays out at most what was escrowed;
  - each request's running total is above the last one the seller is shown to have accepted, or equal to it for a request that asked for nothing;
  - each on-chain movement is recorded once.
