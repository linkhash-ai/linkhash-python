# Every rail at once

One agent can pay on all five rails, from one config, under one budget, in one chain of receipts. This page has:

- the config that sets up every rail;
- a trip paid on all five rails;
- your payment options, tried in your order;
- the same trip, by hand.

[Getting started](getting-started.md) does each step on x402 alone. Read it first.

## Every rail's config

This is the same `provo.setup()` as on x402 alone ([The config: `provo.setup()`](getting-started.md#the-config-provosetup)), with every rail in the file:

<!-- config:every-rail -->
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
  },
  "ucp": {
    "platform_profile_url": "https://agent.example/.well-known/ucp",
    "transports": ["rest", "mcp"],
    "max_amount_per_payment": {"USD": "100", "default": "100"}
  },
  "acp": {"max_amount_per_payment": {"USD": "100", "default": "100"}},
  "card": {"max_amount_per_payment": {"USD": "100", "default": "100"}},
  "stripe": {
    "secret_key": {"env": "STRIPE_TEST_KEY"},
    "shared_payment_tokens": {"payment_method_id": "pm_card_visa"},
    "issuing": {}
  }
}
```

Line by line, beyond x402's. Getting started explains `agent` and `x402`.

- **`batch_settlement`** adds x402's payment channel on that network, beside the `exact` scheme. A seller whose 402 lists it before `exact` is paid by voucher, from one deposit: the SDK takes the first offer it can pay ([Payment channels](channels.md)).
- **`mpp.tempo`** sets up MPP on Tempo's testnet (chain 42431). It names:
  - the payer's key, from an environment variable;
  - the token, pathUSD;
  - pympp's cap per payment, in the token;
  - the RPC;
  - what an MPP session made from it may lock up in escrow.
- **`ucp`** names your platform's UCP profile, sent as `UCP-Agent`, and the transports you check out over: REST, and a business's MCP endpoint.
- **`max_amount_per_payment`** on `ucp`, `acp` and `card` is each checkout and card rail's own cap per payment. It applies on every payment handler, and is decided before any credential is asked for. Here it is 100 USD, and 100 in any other currency (`"default"`).
  - **Provo's default is 100,** in whatever currency the payment is in. It's what a rail gets when its config sets no cap, as if `{"default": "100"}` were written there. Set your own, or `false` to turn a rail's cap off. A cap that names currencies but no `"default"` keeps 100 for the others.
  - **A default is logged each time it's used,** with the currency, since 100 is a different sum in each. 100 USD, 100 JPY and 100 KWD are far apart. Name the currencies you pay in to keep the default from being used.
- **`stripe`** is the agent's Stripe account, for every rail it takes part in.
  - `shared_payment_tokens` is UCP's and ACP's credential step. For each checkout, it issues a token from your account to the business's Stripe profile, at the checkout's total.
  - `issuing` puts Stripe Issuing on the card rail, where Provo only reads your cards.
  - One key serves both, so it must be able to issue tokens.
  - The card rail's other fields, such as a cardholder Provo may issue cards for and Lithic's section, are on [the cards page](rails/cards.md#from-a-config).
- **Your own credential step** takes the config's place for a checkout. Give it in code, as `credential=`. It can be a payment handler's tokenizer (`ucp.tokenize`), ACP's `delegate_payment`, or your credential provider's ([ACP](rails/acp.md), [UCP](rails/ucp.md)). Sending a card's details is your code, never a setting.

Before it runs, set up the receipt key and `keys/evm.key` as on x402 alone. Set the environment variables it names, `TEMPO_PRIVATE_KEY` and `STRIPE_TEST_KEY`. Each rail's SDK must be installed ([Install](getting-started.md#install)). A rail whose SDK isn't installed raises `ImportError` at `setup()`, saying what to install. UCP's MCP SDK is the exception: it is asked for at the first checkout over MCP.

**Sync and async, on every rail.** The sync clients are made once and kept:

- `rails.x402`, a `requests.Session`;
- `rails.ucp` and `rails.acp`, each an `httpx.Client`;
- `rails.cards`, as `{"stripe": …}`, holding what `card.stripe.attach()` returns.

The async clients are x402's httpx client, MPP's, and the checkouts'. They are made for each `apay` or `aquote` call, and closed when it ends. Each `pay()` or `quote()` with these rails makes them too, and runs them to completion. Only a card has no async client.

x402's and MPP's async clients send through the transports of `setup(…, connections=…)` when you give one, so connections to sellers stay open between calls ([Sync and async](getting-started.md#the-config-provosetup)).

MPP has no sync client of its own. `pay()` with rails from `setup()` pays it all the same, beside a card in one `options=` list too. An MPP client you attach yourself is async, so it pays through `apay()` only. Cards are sync only: `apay()` and `aquote()` refuse one with `TypeError`, before asking the merchant anything.

<!-- example:rails-setup -->
```python
import asyncio
import json
from pathlib import Path

from linkhash import provo

rails = provo.setup("provo.json", policy=provo.NO_POLICY)  # every rail it sets up, attached with one receipt key
print([r["rail"] for r in rails.list_rails() if r["status"] == "configured"])

saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []

def keep(p):
    for r in p.receipts:
        receipts.append(r.to_dict())
        with saved.open("a") as f:
            f.write(json.dumps(receipts[-1]) + "\n")

def this_payment():  # the agent's name comes from the config
    return {
        "idempotency_key": f"trip-{len(receipts) + 1}",
        "prev_hash": receipts[-1]["receiptHash"] if receipts else None,
    }

keep(provo.pay("https://api.example.com/data", rails=rails, **this_payment()))  # x402, sync
keep(asyncio.run(provo.apay("https://optimizer.example/route", rails=rails, **this_payment())))  # MPP: async here; provo.pay would pay it too
print([(r["railDetail"]["rail"], r["outcome"]["status"]) for r in receipts])
```
<!-- /example:rails-setup -->

It prints:

```text
['x402', 'mpp', 'acp', 'ucp', 'card']
[('x402', 'settled'), ('mpp', 'settled')]
```

## A trip on every rail, under one budget

One agent pays on five rails under one budget, with every client from the config above:

- a data API over x402;
- a route optimizer over MPP;
- a fare at an ACP shop;
- a hotel at a UCP business;
- a booking by card.

Each currency's budget is its own, and what is left of the USD budget is less than the next USD payment. So the UCP checkout and the card are refused before anything is signed.

<!-- example:basics-trip -->
```python
import asyncio
import json
import os
from pathlib import Path

from stripe import StripeClient

from linkhash import provo

saved = Path("trip-receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []
budget = provo.policy(  # one budget, made once, for every payment of the trip
    policy_id="trip",
    budget={"USDC": "0.01", "pathUSD": "0.01", "USD": "0.015"},  # each currency on its own: nothing is converted
    receipts=receipts,
)
rails = provo.setup("provo.json", policy=budget)  # every rail, from the config above, under the one budget
stripe = StripeClient(os.environ["STRIPE_TEST_KEY"])  # your agent's own, for its own card steps

def this_payment():  # what each payment says: its key, the receipt it links to (the agent: the config's)
    return {
        "idempotency_key": f"trip-{len(receipts) + 1}",
        "prev_hash": receipts[-1]["receiptHash"] if receipts else None,
    }

def attempt(name, go):
    try:
        p = go()
    except provo.PolicyBlocked as e:  # refused before anything was signed
        print(f"{name}: refused before signing: {e}")
        p = e.payment
    receipts.append(p.receipt.to_dict())  # refused ones too: they keep the chain whole
    with saved.open("a") as f:
        f.write(json.dumps(receipts[-1]) + "\n")

card_now = stripe.v1.issuing.cards.create(  # your agent's own step: a card for this booking
    params={
        "cardholder": os.environ["STRIPE_CARDHOLDER"],
        "currency": "usd",
        "type": "virtual",
        "status": "active",
        "spending_controls": {"spending_limits": [{"amount": 1, "interval": "all_time"}]},
    },
    options={"idempotency_key": f"card-trip-{len(receipts) + 1}"},
)

def charge(card_id):  # the merchant charges the card (test mode: Stripe's test helpers do it)
    auth = stripe.v1.test_helpers.issuing.authorizations.create(params={"card": card_id, "amount": 1})
    return stripe.v1.test_helpers.issuing.authorizations.capture(auth.id)

fare = {"line_items": [{"id": "fares", "quantity": 1}], "currency": "usd", "capabilities": {}}
room = {
    "line_items": [{"item": {"id": "fares"}, "quantity": 1}],
    "payment": {"instruments": [{"id": "card-1", "handler_id": "stripe_payments", "type": "card", "selected": True}]},
}
shop, business = "https://shop.example/acp", "https://shop.example/ucp"
attempt("x402", lambda: provo.pay("https://api.example.com/data", rails=rails, **this_payment()))
attempt("mpp", lambda: asyncio.run(provo.apay("https://optimizer.example/route", rails=rails, **this_payment())))
attempt("acp", lambda: provo.pay(shop, options=provo.acp(cart=fare, merchant="profile_fare_shop"), rails=rails, **this_payment()))
attempt("ucp", lambda: provo.pay(business, options=provo.ucp(cart=room), rails=rails, **this_payment()))
attempt("card", lambda: provo.pay("https://faredata.example", options=provo.card(card_now.id, charge=charge), rails=rails, **this_payment()))
print("spent", budget.spent, "left", budget.left)
print([(r["railDetail"]["rail"], r["outcome"]["status"]) for r in receipts])
print(provo.verify(receipts, [rails.signer.public_key()]).ok)
```
<!-- /example:basics-trip -->

It prints:

```text
ucp: refused before signing: policy trip: budget, remaining:0.005 (0.01 USD would pass the budget of 0.015 USD, 0.005 USD left)
card: refused before signing: policy trip: budget, remaining:0.005 (0.01 USD would pass the budget of 0.015 USD, 0.005 USD left)
spent {'USD': '0.01', 'USDC': '0.01', 'pathUSD': '0.01'} left {'USD': '0.005', 'USDC': '0', 'pathUSD': '0'}
[('x402', 'settled'), ('mpp', 'settled'), ('acp', 'settled'), ('ucp', 'policy_blocked'), ('card', 'policy_blocked')]
True
```

- **One object, every rail.** The budget is given once, to `setup()`. It decides, holds and counts each payment, whichever rail pays it. The UCP checkout is refused before its token is asked for, and the card before the merchant ever sees it.
- **The credential steps come from the config.** For each checkout, the agent's Stripe account (`stripe.shared_payment_tokens`) issues a shared payment token at the checkout's total. The ACP fare's token goes to the merchant's Stripe profile (`merchant=`). The UCP room's goes to the profile its Stripe handler names. Pass `credential=` for a step of your own.
- **Your own steps stay yours.** The agent issues its card with its own Stripe client, and the merchant charges it. Provo's client, from the config, only reads the card.
- **Refused payments are receipts too.** Keep them, linked, so the chain stays whole. They count nothing against the budget.

## Your options, in your order

`options=` lists what you may pay with. `pay()` tries each in your order, under one idempotency key, until one pays ([the rules](getting-started.md#pay-on-any-rail)). Here your budget has too little USDC, so x402's price is refused, and the card pays:

<!-- example:basics-options -->
```python
import os

from stripe import StripeClient

from linkhash import provo

budget = provo.policy(policy_id="data", budget={"USDC": "0.001", "USD": "0.01"}, receipts=[])  # USDC: not enough
rails = provo.setup("provo.json", policy=budget)  # the config above, under your budget
stripe = StripeClient(os.environ["STRIPE_TEST_KEY"])  # your agent's own, for its card
card = stripe.v1.issuing.cards.create(  # your agent's own step: a card for this purchase, limited to 0.01 USD
    params={
        "cardholder": os.environ["STRIPE_CARDHOLDER"],
        "currency": "usd",
        "type": "virtual",
        "status": "active",
        "spending_controls": {"spending_limits": [{"amount": 1, "interval": "all_time"}]},
    },
    options={"idempotency_key": "card-data-1"},
)

def charge(card_id):  # the merchant charges the card (test mode: Stripe's test helpers do it)
    auth = stripe.v1.test_helpers.issuing.authorizations.create(params={"card": card_id, "amount": 1})
    return stripe.v1.test_helpers.issuing.authorizations.capture(auth.id)

p = provo.pay(
    "https://api.example.com/data",
    rails=rails,
    options=["x402", provo.card(card.id, charge=charge)],  # yours, in your order: x402, then the card
    idempotency_key="data-1",
    prev_hash=None,
)
made = [r.to_dict() for r in p.receipts]  # save every one, in order
print([(r["railDetail"]["rail"], r["outcome"]["status"]) for r in made])
print({r["idempotencyKey"] for r in made}, made[1]["prevReceiptHash"] == made[0]["receiptHash"])  # one key, one chain
```
<!-- /example:basics-options -->

It prints:

```text
[('x402', 'policy_blocked'), ('card', 'settled')]
{'data-1'} True
```

Both receipts are under the one idempotency key, linked in one chain: the refusal first, then the card's payment.

Inside one option, Provo chooses what the protocol leaves open:

- On a checkout, the merchant's payment provider comes first. A Stripe token pays only a merchant whose provider is Stripe ([Paying a checkout through Stripe](rails/acp.md#paying-a-checkout-through-stripe-acp-and-ucp)).
- Of several cards in `provo.card([…])`, the most locked one goes first, then the next if it's declined ([Cards](rails/cards.md)).

## The same trip, by hand

This is the trip above, by hand. All five rails are attached with no config, and each payment is made in its own `payment()` block. The receipts form one chain, checked at the end with every rail's own checks.

Each client is attached with `policy=`. Here it is none, said outright (`NO_POLICY`). Under your own limits, give each `attach()` the policy instead ([Where each rail decides](limits.md#where-each-rail-decides)).

<!-- example:rails-all -->
```python
import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from eth_account import Account
from mpp.methods.tempo import TempoAccount
from mpp.methods.tempo import client as tempo
from stripe import StripeClient
from x402 import x402ClientSync
from x402.mechanisms.evm.exact import register_exact_evm_client
from x402.mechanisms.evm.signers import EthAccountSigner

from linkhash.provo import NO_POLICY, LocalSigner, payment, verify
from linkhash.provo.rails import acp, mpp, ucp, x402
from linkhash.provo.rails.card import stripe as card

signer = LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"]))  # one key: one agent, one chain

# Attach once, at start-up: one client per rail, each with the policy that decides its payments (here, none).
x402_client = x402ClientSync()
register_exact_evm_client(x402_client, EthAccountSigner(Account.from_key(os.environ["EVM_PRIVATE_KEY"])))
data = x402.attach(signer, x402_client, policy=NO_POLICY)
PATH_USD = "0x20c0000000000000000000000000000000000000"
tempo_account = TempoAccount.from_key(os.environ["TEMPO_PRIVATE_KEY"])
meter = mpp.attach(
    signer,
    [tempo.charge(account=tempo_account, chain_id=42431, currency=PATH_USD, max_amount="1", max_amount_decimals=6)],
    policy=NO_POLICY,
)
shop = acp.attach(signer, httpx.Client(base_url="https://shop.example/acp"), policy=NO_POLICY)
psp = acp.attach(signer, httpx.Client(base_url="https://psp.example"), policy=NO_POLICY)
platform = {"UCP-Agent": 'profile="https://agent.example/.well-known/ucp"'}
business = ucp.attach(signer, httpx.Client(base_url="https://shop.example/ucp", headers=platform), policy=NO_POLICY)
tokenizer = ucp.attach(signer, httpx.Client(base_url="https://tokenizer.example/ucp"), policy=NO_POLICY)
stripe = StripeClient(os.environ["STRIPE_TEST_KEY"])
cards = card.attach(signer, stripe, policy=NO_POLICY)  # Provo only reads the agent's cards

saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []

def block():
    """The next payment() block: a fresh idempotency key, linked to the last receipt."""
    return payment(
        agent_name="trip-agent",
        idempotency_key=f"trip-{len(receipts) + 1}",
        prev_hash=receipts[-1]["receiptHash"] if receipts else None,
    )

def keep(p):
    """Save every receipt, whatever happened: the next block links to it."""
    receipts.append(p.receipt.to_dict())
    with saved.open("a") as f:
        f.write(json.dumps(receipts[-1]) + "\n")

my_card = {  # the card to delegate, sent to your provider: its number is never recorded
    "type": "card",
    "card_number_type": "fpan",
    "number": "4242424242424242",
    "exp_month": "12",
    "exp_year": "2030",
    "display_card_funding_type": "credit",
    "display_brand": "visa",
    "display_last4": "4242",
    "metadata": {},
}

def check_out():  # ACP: the session, the delegated token, complete
    fare = {"line_items": [{"id": "fares", "quantity": 1}], "currency": "usd", "capabilities": {}}
    session = shop.post("/checkout_sessions", json=fare).json()
    total = next(t["amount"] for t in session["totals"] if t["type"] == "total")
    allowance = {"reason": "one_time", "max_amount": total, "currency": session["currency"]}
    expires = (datetime.now(UTC) + timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%SZ")
    allowance.update(checkout_session_id=session["id"], merchant_id="fare-shop", expires_at=expires)
    risk = [{"type": "card_testing", "score": 1, "action": "authorized"}]  # your own assessment
    request = {"payment_method": my_card, "allowance": allowance, "risk_signals": risk, "metadata": {}}
    token = psp.post("/agentic_commerce/delegate_payment", json=request).json()["id"]
    instrument = {"type": "card", "credential": {"type": "spt", "token": token}}
    paid_with = {"handler_id": "card_tokenized", "instrument": instrument}
    shop.post(f"/checkout_sessions/{session['id']}/complete", json={"payment_data": paid_with})

def check_out_ucp():  # UCP: the checkout, a token bound to it, complete
    checkout = business.post("/checkout-sessions", json={"line_items": [{"item": {"id": "fares"}, "quantity": 1}]}).json()
    total = next(t["amount"] for t in checkout["totals"] if t["type"] == "total")
    binding = {"type": "dev.ucp.shopping.checkout", "id": checkout["id"]}
    limits = {"max_amount": total, "currency": checkout["currency"]}
    credential = tokenizer.post("/tokenize", json={"binding": binding, "usage_limits": limits}).json()
    instrument = {"id": "card-1", "handler_id": "stripe_payments", "type": "card", "credential": credential}
    business.post(f"/checkout-sessions/{checkout['id']}/complete", json={"payment": {"instruments": [instrument]}})

def pay_by_card():  # the agent's own card for one purchase; the merchant charges it (here, Stripe's test helpers)
    issued = stripe.v1.issuing.cards.create(
        params={
            "cardholder": os.environ["STRIPE_CARDHOLDER"],
            "currency": "usd",
            "type": "virtual",
            "status": "active",
            "spending_controls": {"spending_limits": [{"amount": 1, "interval": "all_time"}]},
        },
        options={"idempotency_key": f"card-{len(receipts) + 1}"},
    )
    cards.paying_with(issued.id, merchant="Fare Data Ltd")
    auth = stripe.v1.test_helpers.issuing.authorizations.create(params={"card": issued.id, "amount": 1})
    stripe.v1.test_helpers.issuing.authorizations.capture(auth.id)

async def optimize():  # MPP pays through an async client: open the block inside the coroutine
    with block() as p:
        await meter.get("https://optimizer.example/route")
    return p

with block() as p:
    data.get("https://api.example.com/data")  # x402
keep(p)
keep(asyncio.run(optimize()))  # MPP
with block() as p:
    check_out()  # ACP
keep(p)
with block() as p:
    check_out_ucp()  # UCP
keep(p)
with block() as p:
    pay_by_card()  # a card
keep(p)

# After: check the whole chain. verify() runs every rail's own checks too.
report = verify(receipts, [signer.public_key()])
print([(r["railDetail"]["rail"], r["outcome"]["status"]) for r in receipts])
print(report.ok, report.count, report.chains)
```
<!-- /example:rails-all -->

It prints:

```text
[('x402', 'settled'), ('mpp', 'settled'), ('acp', 'settled'), ('ucp', 'settled'), ('card', 'settled')]
True 5 1
```
