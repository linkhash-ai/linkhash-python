# UCP (`linkhash.provo.rails.ucp`)

[UCP](https://ucp.dev), the Universal Commerce Protocol, is a business's checkout. UCP calls the agent the platform. It works in three steps:

1. The agent creates a checkout.
2. The business prices it.
3. The agent completes it with a payment credential from one of the business's payment handlers.

Use UCP when the business you pay serves it. UCP has four bindings, and Provo supports two:

- **REST:** `/checkout-sessions`, then `/complete`.
- **MCP:** the same operations, as MCP tools.

A checkout also needs a payment credential, and sometimes the user's mandates:

- **The payment credential** comes from a payment handler the business lists, in its `/.well-known/ucp` profile and on each checkout.
- **With Stripe's handler** (`com.stripe.payments`), the credential is a Stripe shared payment token, limited to an amount. The handler's tokenizer (`/tokenize`) binds it to the checkout. One from your own Stripe account is bound to the seller, and names the checkout only in its metadata ([Paying a checkout through Stripe](acp.md#paying-a-checkout-through-stripe-acp-and-ucp)).
- **The user's mandates.** A business that uses UCP's AP2 extension signs its checkouts, and asks for the user's AP2 mandates at `complete`. [A UCP checkout under the user's mandates](../mandates.md#a-ucp-checkout-under-the-users-mandates) covers them. This page says only what they change for the checkout ([Signed checkouts](#signed-checkouts-ucps-ap2-extension)).

Provo signs one receipt for each checkout you complete or cancel, and links it to your previous receipt ([How it works](../concepts.md)).

UCP's official SDK, [`ucp-sdk`](https://pypi.org/project/ucp-sdk/), holds UCP's schemas as models. It is not a client. You, or `pay()`, make the calls with your own client, and Provo reads every answer through those models, for UCP 2026-08-25.

**UCP's own docs are authoritative for UCP itself.** They are [ucp.dev](https://ucp.dev), `ucp-sdk` for its schemas, and the [MCP Python SDK's docs](https://py.sdk.modelcontextprotocol.io/) for UCP over MCP.

This page shows where Provo fits around a checkout's calls. Its examples are one way to make those calls, so check them against those docs.

## Install

```bash
pip install "httpx>=0.28"     # UCP over REST, and your handler's tokenizer: through your httpx client
pip install "ucp-sdk==0.5.0"  # UCP's models, which Provo reads every answer through
pip install "mcp==2.3.0"      # only for UCP over MCP
pip install "stripe==17.0.0"  # only for Stripe's shared payment tokens from your own account
```

Install these beside Provo itself ([Install](../getting-started.md#install)). Signed checkouts and the user's mandates also need AP2's SDK ([AP2 mandates, Install](../mandates.md#install)). A UCP payment needs no other rail's SDK.

## Pay with `pay()`

`provo.quote()` opens a checkout and quotes it. `provo.pay(q, …)` then pays that checkout.

`provo.ucp(cart=…, credential=…)` says two things:

- `cart` is what to open, in the form UCP's create call takes. The instrument you pay with goes in its `payment.instruments`.
- `credential` is how to get the instrument's credential. It is a step of yours, called a credential step.

Here the step is `ucp.tokenize`, which asks the handler's tokenizer:

<!-- example:rails-ucp-pay -->
```python
import json
import os
from pathlib import Path

import httpx

from linkhash import provo
from linkhash.provo import LocalSigner
from linkhash.provo.rails import ucp

signer = LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"]))
platform = {"UCP-Agent": 'profile="https://agent.example/.well-known/ucp"'}  # your UCP profile
shop = ucp.attach(signer, httpx.Client(headers=platform), policy=provo.NO_POLICY)  # to any business: pay() names its endpoint
tokenizer = ucp.attach(signer, httpx.Client(base_url="https://tokenizer.example/ucp"), policy=provo.NO_POLICY)  # its handler's

# both clients take part in one payment: attach them with the same policy. If they differ, every policy of both
# decides it, and a warning says so (Your own limits: when one payment uses two clients)
saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []

card = {"type": "pan", "number": "4242424242424242", "expiry_month": 12, "expiry_year": 2030}  # what to tokenize
instrument = {"id": "card-1", "handler_id": "stripe_payments", "type": "card", "selected": True}
cart = {"line_items": [{"item": {"id": "fares"}, "quantity": 1}], "payment": {"instruments": [instrument]}}
checkout = provo.ucp(cart=cart, credential=ucp.tokenize(tokenizer, credential=card))
q = provo.quote("https://shop.example/ucp", rails=[shop], options=checkout)  # opens the checkout: its total is the offer
print(q.status.value, q.offer["amount"], q.checkout)

p = provo.pay(
    q,  # that checkout, read again, then completed: its total now is what your policies decide
    rails=[shop],
    agent_name="trip-agent",
    idempotency_key=f"trip-{len(receipts) + 1}",
    prev_hash=receipts[-1]["receiptHash"] if receipts else None,
)
with saved.open("a") as f:
    f.write(json.dumps(p.receipt.to_dict()) + "\n")
print(p.receipt.to_dict()["railDetail"]["rail"], p.receipt.status, p.checkout["status"])
```
<!-- /example:rails-ucp-pay -->

It prints:

```text
offered {'amount': '0.01', 'currency': 'USD'} chk_1
ucp settled completed
```

What `pay()` does, in its own `payment()` block:

1. It opens the checkout from `cart=`. When it pays a quote, it reads the quote's checkout again instead. The checkout's total, as it is now, is what your policies decide.
2. It gives the checkout to your credential step, which returns the instrument's credential.
3. It completes the checkout with the instrument. It hands back the receipt (`p.receipt`), the reply (`p.response`) and the checkout (`p.checkout`). When something ended the payment, it also hands back the error (`p.error`).

`pay(url, …, options=provo.ucp(cart=…, credential=…))` does the same in one call, with no quote first. `url` is the business's UCP endpoint, where `/checkout-sessions` is, as its profile names it.

The instrument paid with is the one the checkout selects, or else the cart's. UCP prices a checkout by its instrument, so the cart names one. A business that doesn't echo it back is paid with the cart's instrument.

**The credential step** is one of these:

| Step | When | What it does |
|---|---|---|
| `ucp.tokenize(tokenizer, credential=…)` | A handler with a tokenizer, such as Stripe's | Asks the tokenizer (`/tokenize`) for a token bound to the checkout (`binding`) and limited to its total (`usage_limits`). `limit=` caps it lower, in minor units. `credential=` is what to tokenize, as your handler takes it. The step returns what the tokenizer returns. It sends what you tokenize, such as a card's details, so it is always your code, never a setting. A `card` or `pan` credential logs a warning, since Provo can't tell from a card's details whether the card is locked to a merchant ([Cards](cards.md)) |
| `ucp.issue_shared_payment_token(shop, key=…, payment_method="pm_…")` | Stripe's handler, without a tokenizer of your own | Issues a Stripe shared payment token from your Stripe account for each checkout. It goes to the Stripe profile the checkout's `com.stripe.payments` handler names, or to another one that `seller=` names. It is limited as a tokenizer's token is. The step returns `{"type": "stripe_payment_token", "token": "spt_…"}`. A checkout whose handlers don't include Stripe's is refused before anything is issued (`provo.NotTaken`), and `pay()` moves on to your next option. Stripe's rules for these tokens are in [Paying a checkout through Stripe](acp.md#paying-a-checkout-through-stripe-acp-and-ucp) |
| Any function of yours | A handler of your own | Takes the checkout, a dict, and returns the credential. It may be async with `apay` |

Attach the tokenizer's client too, as above. Your policies decide the token's limit before it is asked for, and the limit becomes the receipt's `intent.maxMoney`.

**Under UCP's AP2 extension**, the business has signed the checkout. When you give the user's mandates (`mandates=`), `pay()` follows AP2's order:

1. `ucp.mandates()` checks the business's signature, when you gave its keys. Then your policies decide, then the mandate, and it closes both mandates.
2. Your credential step is given the payment mandate too, as `credential(checkout, payment_mandate)`, for your credential provider (`provo.ucp(…, credential_provider=…)`). What it returns is the credential.
3. The checkout mandate goes with `complete`.

With no mandate given, a signed checkout is never completed (`ucp.MandateRequired`). The whole flow is in [A UCP checkout under the user's mandates](../mandates.md#a-ucp-checkout-under-the-users-mandates).

## From a config

With `provo.setup()`, the config's `ucp` section makes the client and attaches it, with your platform's profile as its `UCP-Agent`. The agent's Stripe account (`stripe.shared_payment_tokens`) is the credential step. It issues each checkout's token to the Stripe profile the checkout's handler names:

<!-- example:rails-ucp-setup -->
```python
import json
from pathlib import Path

from linkhash import provo

rails = provo.setup(
    {
        "agent": {"name": "trip-agent", "receipt_signing_key": {"env": "PROVO_AGENT_SEED"}},
        "ucp": {
            "platform_profile_url": "https://agent.example/.well-known/ucp",  # sent as UCP-Agent
            "max_amount_per_payment": {"USD": "100", "default": "100"},
        },
        "stripe": {
            "secret_key": {"env": "STRIPE_TEST_KEY"},
            "shared_payment_tokens": {"payment_method_id": "pm_card_visa"},  # the agent's Stripe account pays
        },
    },
    policy=provo.NO_POLICY,  # none here, said outright (Your own limits)
)

saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []

instrument = {"id": "card-1", "handler_id": "stripe_payments", "type": "card", "selected": True}
cart = {"line_items": [{"item": {"id": "fares"}, "quantity": 1}], "payment": {"instruments": [instrument]}}
p = provo.pay(
    "https://shop.example/ucp",
    rails=rails,
    options=provo.ucp(cart=cart),
    idempotency_key=f"trip-{len(receipts) + 1}",
    prev_hash=receipts[-1]["receiptHash"] if receipts else None,
)
with saved.open("a") as f:
    f.write(json.dumps(p.receipt.to_dict()) + "\n")
print(p.receipt.status, p.receipt.to_dict()["railDetail"]["credentialType"])
```
<!-- /example:rails-ucp-setup -->

It prints:

```text
settled stripe_payment_token
```

The same config as a file is `provo.json` ([The config: `provo.setup()`](../getting-started.md#the-config-provosetup)).

- **`ucp.max_amount_per_payment`** is UCP's own cap per payment, per currency, with `"default"` for the other currencies. When the config gives none, the cap is 100, and each use of it is logged. A checkout over the cap is refused before any credential is asked for.
- **`ucp.transports`** lists the bindings you check out over. It is `["rest"]` unless you say otherwise. Add `"mcp"` for [Over MCP](#over-mcp).
- **Your own step still works,** and takes the config's place: `provo.ucp(cart=…, credential=ucp.tokenize(…))`.

## The building block: `attach()` and `payment()`

`pay()` is built on two pieces you can use yourself, to make UCP's calls your own way.

1. `attach(signer, http, policy=…)` adds event hooks to your httpx client (`httpx.Client` or `httpx.AsyncClient`) and returns it. The policy decides every payment made through that client. `policy=` is required, so give `NO_POLICY` to pay with none. Attach every client you check out through: the business's, and your handler's tokenizer, if it has one.
2. Make the calls inside a `payment()` block. The block watches them and sets `p.receipt` when it ends.

<!-- example:rails-ucp -->
```python
import json
import os
from pathlib import Path

import httpx

from linkhash.provo import NO_POLICY, LocalSigner, payment
from linkhash.provo.rails.ucp import attach

signer = LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"]))
platform = {"UCP-Agent": 'profile="https://agent.example/.well-known/ucp"'}  # your UCP profile
shop = attach(signer, httpx.Client(base_url="https://shop.example/ucp", headers=platform), policy=NO_POLICY)  # the business
tokenizer = attach(signer, httpx.Client(base_url="https://tokenizer.example/ucp"), policy=NO_POLICY)  # its handler's: attached too

saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []

with payment(
    agent_name="trip-agent",
    idempotency_key=f"trip-{len(receipts) + 1}",
    prev_hash=receipts[-1]["receiptHash"] if receipts else None,
) as p:
    checkout = shop.post("/checkout-sessions", json={"line_items": [{"item": {"id": "fares"}, "quantity": 1}]}).json()
    total = next(t["amount"] for t in checkout["totals"] if t["type"] == "total")
    credential = tokenizer.post(
        "/tokenize",
        json={
            "credential": {"type": "pan", "number": "4242424242424242", "expiry_month": 12, "expiry_year": 2030},
            "binding": {"type": "dev.ucp.shopping.checkout", "id": checkout["id"]},
            "usage_limits": {"max_amount": total, "currency": checkout["currency"]},  # becomes intent.maxMoney
        },
    ).json()
    instrument = {"id": "card-1", "handler_id": "stripe_payments", "type": "card", "selected": True}
    shop.post(
        f"/checkout-sessions/{checkout['id']}/complete",
        json={"payment": {"instruments": [{**instrument, "credential": credential}]}},
    )

with saved.open("a") as f:
    f.write(json.dumps(p.receipt.to_dict()) + "\n")
print(p.receipt.to_dict()["railDetail"]["rail"], p.receipt.status)
```
<!-- /example:rails-ucp -->

It prints `ucp settled`.

- **Fetch the checkout inside the block, before `complete`.** Create, update or fetch it there, so Provo knows its total before anything is paid. Under a policy this is required. Without the total, `complete` is refused before it is sent.
- **Where it's decided.** When you ask a tokenizer for a token, your policies decide at that request, on the token's limit (its `usage_limits`). Otherwise they decide at `complete`, on the checkout's total. UCP's own cap (`attach(…, max_amount_per_payment=…)`) is checked at the same points.
- **The offer** is the total of the checkout that `complete` is for, as the block last fetched it. That is what your policies and the mandate check. If the block fetched no checkout, the offer comes from `complete`'s reply.
- **`intent.maxMoney`** is the token's `usage_limits.max_amount` when the block asked for a token. Otherwise it is the total.
- **How final.** A completed checkout is `reversible_window` by default, since the usual handlers take cards. If one of your handlers moves money that can't be taken back, such as a stablecoin transfer, name it by `handler_id`: `attach(signer, http, policy=…, finality={"my_crypto_handler": "irreversible"})`. Pass the same to `resolve(...)`.
- **The idempotency key.** UCP requires an `Idempotency-Key` on `complete` and `cancel`. If your request has none, Provo sets it to the block's idempotency key. UCP says to retry a lost `complete` only with the same key, and only after Get Checkout couldn't tell how it ended.
- **One payment per block.** After a `complete`, another `complete` or a `cancel` in the same block isn't sent (`provo.OnePaymentPerBlock`). After a `cancel`, a `complete` is still sent, and can charge. A `complete` with no block open isn't sent either (`provo.NoPaymentBlock`).
- **No receipt without a payment.** A block with no `complete` or `cancel` gives no receipt, since browsing isn't paying. The exceptions are payments stopped earlier. A token request or `ucp.mandates()` that is stopped gives a receipt: `policy_blocked` when refused, `pending` when a person must approve it, `failed` when the policy engine can't answer. A token request is also `failed` when the checkout is signed and its mandates aren't closed yet, and `ucp.mandates()` when you gave `business_keys` and the business's signature is missing or doesn't hold. A credential step that fails after `ucp.mandates()` closed the user's mandates gives one too: `failed`, with `validation_failed`.

## Over MCP

UCP's MCP binding has the same checkout operations, as MCP tools: `create_checkout`, `get_checkout`, `update_checkout`, `complete_checkout` and `cancel_checkout`.

`attach_mcp(signer, session, policy=…)` watches your MCP client session's `call_tool` and returns the session. The session can be the official [MCP SDK](https://pypi.org/project/mcp/)'s `Client` or `ClientSession`, or anything with an async `call_tool`. The receipt is the same as over REST, with `railDetail.transport: "mcp"`.

**Give `attach_mcp` the business's URL** as `business=`, the URL where its profile is. An MCP checkout has no URL of its own. With `business=`, each receipt names the business as whom it pays (`intent.to.url`, `railDetail.business`), and a policy's `merchant_allowlist` matches that. Without it, `intent.to` names only the checkout, and an allowlist refuses the payment. `railDetail.business` may still name the business, as its order link does.

**With `pay()`:** call `await provo.apay(endpoint, rails=[session], options=provo.ucp(cart=…, credential=…, profile=…))` with the session that `attach_mcp()` returned. `profile` is your UCP profile's URL, sent in each call's `meta`. Your credential step may be sync or async. `ucp.tokenize` on an `httpx.AsyncClient` is async.

<!-- example:rails-ucp-mcp-pay -->
```python
import asyncio
import json
import os
from pathlib import Path

import httpx
from mcp import Client

from linkhash import provo
from linkhash.provo import LocalSigner
from linkhash.provo.rails import ucp

signer = LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"]))
tokenizer = ucp.attach(signer, httpx.AsyncClient(base_url="https://tokenizer.example/ucp"), policy=provo.NO_POLICY)  # over REST

saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []

card = {"type": "pan", "number": "4242424242424242", "expiry_month": 12, "expiry_year": 2030}
instrument = {"id": "card-1", "handler_id": "stripe_payments", "type": "card", "selected": True}
cart = {"line_items": [{"item": {"id": "fares"}, "quantity": 1}], "payment": {"instruments": [instrument]}}


async def main():
    async with Client("https://shop.example/ucp/mcp") as client:  # the business's MCP endpoint
        shop = ucp.attach_mcp(signer, client, business="https://shop.example", policy=provo.NO_POLICY)  # whom it pays
        return await provo.apay(
            "https://shop.example/ucp/mcp",
            rails=[shop],
            agent_name="trip-agent",
            idempotency_key=f"trip-{len(receipts) + 1}",
            prev_hash=receipts[-1]["receiptHash"] if receipts else None,
            options=provo.ucp(
                cart=cart,
                credential=ucp.tokenize(tokenizer, credential=card),
                profile="https://agent.example/.well-known/ucp",  # your UCP profile, in each call's meta
            ),
        )


p = asyncio.run(main())
with saved.open("a") as f:
    f.write(json.dumps(p.receipt.to_dict()) + "\n")
d = p.receipt.to_dict()
print(d["railDetail"]["transport"], p.receipt.status, d["intent"]["to"]["url"])
```
<!-- /example:rails-ucp-mcp-pay -->

It prints:

```text
mcp settled https://shop.example
```

- **From a config** whose `ucp.transports` lists `"mcp"`, call `await provo.apay(endpoint, rails=rails, options=provo.ucp(cart=…, transport="mcp"))`.
  - It makes an MCP session to the business's MCP endpoint for the call. That is the MCP SDK's `Client(endpoint)`, or your own client from `setup(…, mcp_client=…)`.
  - The session is attached with the config's UCP settings. The config's profile goes in each call's `meta`. The config's credential, a Stripe shared payment token, is asked of Stripe directly.
  - Whom it pays is the endpoint's origin. When the business serves MCP somewhere else, give the business's URL as `provo.ucp(merchant=…)`.
- **A quote goes over MCP too.** `await provo.aquote(endpoint, rails=[session], options=provo.ucp(cart=…))` opens the checkout with `create_checkout` and reads it with `get_checkout`. `rails=rails` with `transport="mcp"` works too. `apay(q, …)` then completes that checkout.

**The building block, over MCP,** is the same `payment()` block, with the tools called through the attached session:

<!-- example:rails-ucp-mcp -->
```python
import asyncio
import json
import os
from pathlib import Path

import httpx
from mcp import Client

from linkhash.provo import NO_POLICY, LocalSigner, payment
from linkhash.provo.rails.ucp import attach, attach_mcp

signer = LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"]))
META = {"ucp-agent": {"profile": "https://agent.example/.well-known/ucp"}}  # your UCP profile, on every call
tokenizer = attach(signer, httpx.AsyncClient(base_url="https://tokenizer.example/ucp"), policy=NO_POLICY)  # the handler's, over REST

saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []

async def main():
    async with Client("https://shop.example/ucp/mcp") as client:  # the business's MCP endpoint
        shop = attach_mcp(signer, client, policy=NO_POLICY)
        with payment(
            agent_name="trip-agent",
            idempotency_key=f"trip-{len(receipts) + 1}",
            prev_hash=receipts[-1]["receiptHash"] if receipts else None,
        ) as p:
            cart = {"line_items": [{"item": {"id": "fares"}, "quantity": 1}]}
            checkout = (await shop.call_tool("create_checkout", {"meta": META, "checkout": cart})).structured_content
            total = next(t["amount"] for t in checkout["totals"] if t["type"] == "total")
            binding = {"type": "dev.ucp.shopping.checkout", "id": checkout["id"]}
            limits = {"max_amount": total, "currency": checkout["currency"]}
            credential = (await tokenizer.post("/tokenize", json={"binding": binding, "usage_limits": limits})).json()
            instrument = {"id": "card-1", "handler_id": "stripe_payments", "type": "card", "credential": credential}
            await shop.call_tool(
                "complete_checkout",
                {"meta": META, "id": checkout["id"], "checkout": {"payment": {"instruments": [instrument]}}},
            )
    return p

p = asyncio.run(main())
with saved.open("a") as f:
    f.write(json.dumps(p.receipt.to_dict()) + "\n")
print(p.receipt.to_dict()["railDetail"]["rail"], p.receipt.to_dict()["railDetail"]["transport"], p.receipt.status)
```
<!-- /example:rails-ucp-mcp -->

It prints `ucp mcp settled`.

- **The idempotency key.** If `complete_checkout` or `cancel_checkout` has no `meta["idempotency-key"]`, Provo sets it to the block's idempotency key.
- **A business outcome** comes back as the checkout, with its messages, as over REST.
- **A JSON-RPC error after `complete_checkout`** is `settlement_unknown`. MCP's own `-32000` means both "connection closed" and UCP's protocol errors, so it can't tell whether the order went through.
- **Only a request refused before it ran is `failed`.** Those are `-32600`, `-32601`, `-32602`, and `-32700`, a parse error.
- **A tool that ran and failed** (`isError`) is `settlement_unknown` too.
- **Quoting and resolving.** `await ucp.aquote_mcp(session, checkout_id, ucp_agent={"profile": …})` and `await ucp.aresolve_mcp(receipt, prev_hash=…, signer=…, session=…, ucp_agent={"profile": …})` call `get_checkout`.

## What the receipt records

`railDetail` holds what UCP said. The first example's receipt ([Pay with `pay()`](#pay-with-pay)) has, besides fields that are `null`:

```json
{
  "rail": "ucp",
  "transport": "rest",
  "sessionId": "chk_1",
  "sessionUrl": "https://shop.example/ucp/checkout-sessions/chk_1",
  "sessionStatus": "completed",
  "business": "https://shop.example",
  "ucpVersion": "2026-08-25",
  "ucpStatus": "success",
  "orderId": "ord_1",
  "orderUrl": "https://shop.example/orders/ord_1",
  "currency": "USD",
  "totalMinor": 1,
  "httpStatus": 200,
  "idempotencyKey": "trip-1",
  "handlerId": "stripe_payments",
  "instrumentType": "card",
  "credentialType": "stripe_payment_token",
  "tokenBindingType": "dev.ucp.shopping.checkout",
  "tokenBindingId": "chk_1",
  "tokenMaxMinor": 1,
  "tokenCurrency": "USD"
}
```

- **Recorded:**
  - the checkout and its order, with the order's id and `permalink_url`;
  - the total, in minor units;
  - the instrument's `handler_id`, `type` and `credential.type`, and its display brand and last digits when the instrument has them;
  - the token's binding and limit;
  - on a signed checkout, the signature's key id, whether it held, and the checkout's hash (`merchantAuthorizationKid`, `merchantAuthorizationVerified`, `checkoutHash`);
  - a request signature's key id ([Request signatures](#request-signatures)).
- **Never recorded:** the credential itself, card details and buyer details.
- **On a refusal:** the first error message's code and severity (`messageCode`, `messageSeverity`). Over MCP, a JSON-RPC error's code (`mcpErrorCode`).

## Outcomes

| What `complete` returned | Receipt |
|---|---|
| The checkout `completed`, with an order | `settled`: the order id and the checkout total (the amount decided, when the reply names another currency); `reversible_window` (cards) unless `finality=` says otherwise |
| `complete_in_progress` | `pending` (the business is working) |
| `requires_escalation`, or a 3-D Secure action (`dev.ucp.common.payment.three_ds_challenge`) | `pending` (payer action: a handoff through `continue_url`, or the challenge's URL) |
| `incomplete` or `ready_for_complete` with an error message (`payment_failed`, `out_of_stock`, …), `canceled`, `ucp.status: "error"`, a `4xx` other than `429` | `failed`: nothing was charged. A `payment_failed` of a total over the token's limit is `limit_exceeded` |
| After `complete`, a status UCP's SDK doesn't declare, or `completed` with no order | `settlement_unknown`: Provo can't tell whether the order was placed, so `resolve()` asks the business again |
| No connection: `complete` raised `httpx.ConnectError` (or `ConnectTimeout`, `PoolTimeout`, `ProxyError`, `UnsupportedProtocol`) out of the block, or inside `pay()` or `apay()` | `failed` (`rail_unavailable`, retry with the same key): it never reached the business |
| A `5xx`, a `429`, no reply, or a `2xx` whose body is neither a checkout nor an error, or can't be read | `settlement_unknown`: it may have charged |
| `cancel`, answered with the checkout `canceled` | `cancelled` |
| `cancel`, answered otherwise | `failed` (`validation_failed`): the business didn't confirm the cancel. The receipt of the `complete` says what was paid |

A connection error you catch inside a block of your own can't be told apart from a lost reply, so let it leave the block.

## Quote, cancel and resolve

**Quoting.** `ucp.quote(http, checkout_id)` fetches a checkout as it is now. Use `await ucp.aquote(...)` from async code, and `await ucp.aquote_mcp(...)` over MCP.

- When the checkout is ready to pay (`ready_for_complete`), its total is the offer.
- When it is closed or not ready, the quote is `unavailable` and says why.
- A quote makes no receipt.

The quote is decided by the policy the client was attached with ([Where each rail decides](../limits.md#where-each-rail-decides)). It first checks what `complete` would check, and it completes nothing and holds nothing:

- **With the business's keys given,** it checks the business's signature on the checkout. If the checkout is unsigned, or the signature doesn't hold, the quote is `unsupported` (`validation_failed`), since `complete` wouldn't be sent.
- **On a checkout the business signed, with the user's mandate open,** it checks the mandate's amount and payee, and the open checkout mandate's merchants and items. These are the checks `ucp.mandates()` makes after your policies when you pay ([A UCP checkout under the user's mandates](../mandates.md#a-ucp-checkout-under-the-users-mandates)). A refusal makes the quote's verdict `deny`.

**The price is the checkout.** As on ACP, the total exists only on a checkout, and paying means completing it. If your agent creates a checkout first to see the price, pay *that* checkout.

- `pay(q, …)` does this for you.
- With the building block, fetch the checkout again inside the block (`GET /checkout-sessions/{id}`) and complete it.
- A new checkout is priced again.
- Under UCP's AP2 extension, the user's mandates are bound to the signed checkout's hash. They only fit the checkout they were written for.

**Cancel** a checkout you won't pay (`POST /checkout-sessions/{id}/cancel`). Inside a `payment()` block, a cancel makes a `cancelled` receipt. Outside one, nothing is recorded. Here the agent looks at a checkout's price and turns it down:

<!-- example:rails-ucp-cancel -->
```python
import json
import os
from pathlib import Path

import httpx

from linkhash.provo import NO_POLICY, LocalSigner, payment
from linkhash.provo.rails import ucp

signer = LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"]))
platform = {"UCP-Agent": 'profile="https://agent.example/.well-known/ucp"'}
shop = ucp.attach(signer, httpx.Client(base_url="https://shop.example/ucp", headers=platform), policy=NO_POLICY)

saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []

cart = {"line_items": [{"item": {"id": "fares"}, "quantity": 1}]}
checkout = shop.post("/checkout-sessions", json=cart).json()  # no block: browsing, no receipt
q = ucp.quote(shop, checkout["id"])  # the checkout as it is now: nothing paid, no receipt
print(q.status.value, q.offer["amount"])

with payment(
    agent_name="trip-agent",
    idempotency_key=f"trip-{len(receipts) + 1}",
    prev_hash=receipts[-1]["receiptHash"] if receipts else None,
) as p:
    shop.post(f"/checkout-sessions/{checkout['id']}/cancel")  # turned down
with saved.open("a") as f:
    f.write(json.dumps(p.receipt.to_dict()) + "\n")
print(p.receipt.status)
```
<!-- /example:rails-ucp-cancel -->

It prints:

```text
offered {'amount': '0.01', 'currency': 'USD'}
cancelled
```

**Resolving.** A `pending` or `settlement_unknown` receipt is open, which means the business hasn't said how the payment ended. `resolve(receipt, prev_hash=…, signer=…, http=client)` calls Get Checkout. Use `await aresolve(...)` from async code, and `aresolve_mcp` over MCP.

- Once the checkout is `completed` or `canceled`, `resolve()` returns a new receipt that resolves the open one, linked after `prev_hash`.
- While the checkout is still open, or the business can't be reached, it returns `None`. Ask again later.
- It never pays again.

Here the last receipt is `pending`, because the business answered `complete_in_progress`. The business has placed the order since:

<!-- example:rails-ucp-resolve -->
```python
import json
import os
from pathlib import Path

import httpx

from linkhash.provo import LocalSigner
from linkhash.provo.rails.ucp import resolve

signer = LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"]))
platform = {"UCP-Agent": 'profile="https://agent.example/.well-known/ucp"'}
saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()]

last = receipts[-1]
print(last["outcome"]["status"])
with httpx.Client(headers=platform) as http:  # yours: it calls Get Checkout at the receipt's sessionUrl
    r = resolve(last, prev_hash=last["receiptHash"], signer=signer, http=http)
if r is None:
    print("still open: ask again later")
else:
    with saved.open("a") as f:
        f.write(json.dumps(r.to_dict()) + "\n")
    d = r.to_dict()
    print(r.status, d["railReference"], d["railDetail"]["resolvesVia"])
```
<!-- /example:rails-ucp-resolve -->

It prints:

```text
pending
settled ord_1 merchant_query
```

## Signed checkouts (UCP's AP2 extension)

A business that uses UCP's AP2 extension signs each checkout (`ap2.merchant_authorization`), and asks for the user's mandates at `complete`. What Provo does with the mandates is in [A UCP checkout under the user's mandates](../mandates.md#a-ucp-checkout-under-the-users-mandates). This section covers how the business's signature is checked.

- **Pass the business's keys** to `attach(..., business_keys=keys)`. These are the `keys[]` of its profile. You can also pass a function that is given each checkout's URL and returns the keys. Over MCP a checkout has no URL, so it is given `None`.
- **The check runs before `complete` is sent,** on the checkout being completed, as last fetched. If the signature doesn't hold, the checkout isn't signed, or the signature can't be read, `ucp.MerchantAuthorizationInvalid` is raised. Nothing is sent, and the receipt is `failed`.
- **AP2's SDK makes the check,** with its `jwt_helper.verify_jwt`. It checks the checkout JWT that AP2's mandates carry: the detached signature, with its checkout put back. So the check needs AP2's SDK, as the mandates do ([AP2 mandates, Install](../mandates.md#install)).
- **Without AP2's SDK,** `attach()` and `attach_mcp()` with the business's keys raise `ImportError` before any call, saying what to install. So does `setup()` when the config gives the keys. Otherwise a checkout the business signs would be paid without the check.
- **With no keys given,** the signature isn't checked, and the receipt records `merchantAuthorizationVerified: null`.

UCP's own rules:

- **The two profiles decide.** The business signs its checkouts, and asks for the mandates, only when its profile and the platform's both list the AP2 extension. A profile is a party's stable identity, cacheable for at least 60 seconds, so it carries no per-session setting.
- **Once on, there's no fallback.** A checkout under the extension can't complete without the user's mandates. With none given, Provo asks for no token and sends no `complete`. A `payment()` block raises `ucp.MandateRequired`, `pay()` returns it as `p.error`, and the receipt is `failed` with `validation_failed`.
- **So a platform that pays both ways has two profiles.** One lists AP2 and one doesn't, and each has rails of its own (`platform_profile_url`). The platform pays each checkout with the rails that opened it.
- **The business's keys go with AP2.** With keys given, Provo completes only a checkout the business signed, and a business signs only under the extension.
- **The signature is ES256, ES384 or ES512.** Its header names the algorithm and the key's `kid`. A checkout signed any other way doesn't hold, whatever keys the business publishes.

## Request signatures

UCP lets a platform sign its requests with RFC 9421 HTTP Message Signatures, the same shape as Web Bot Auth. Signing is yours to do, with your client. With `provo.setup()`, pass `auth={"ucp": your_auth}`, an `httpx.Auth`. It signs the REST requests to the business. It isn't given the request that issues a Stripe token, which goes to Stripe through a client of its own.

When a REST `complete` carries a `Signature-Input`, Provo records its `keyid` and `tag` (`railDetail.signatureKeyId`, `signatureTag`). That ties the payment to the key you publish.

## What to know

- **A reply UCP's SDK doesn't read isn't UCP's.** A checkout, an order or a profile is one only when it has what UCP's schema requires: a checkout's links, its subtotal and total, a payment handler's `version`. Provo treats a reply without them as follows:
  - Before `complete`, `pay()` passes that option over, and a quote is `unavailable`. `pay()` and `ucp.quote()` say what UCP's schema found, and never a value. `provo.quote()` says only that the business opened no checkout.
  - After `complete`, the receipt is `settlement_unknown` until `resolve()` reads a checkout.
  - `discover` offers nothing from such a profile.
  - `check_refunds` lists such an order as unchecked.

  `ucp.read_checkout(reply)` reads an answer the same way, for steps of your own:

<!-- example:rails-ucp-read -->
```python
from linkhash.provo.rails import ucp

reply = {  # a checkout, but for the links UCP's schema requires of one
    "ucp": {"version": "2026-08-25", "status": "success", "payment_handlers": {}},
    "id": "chk_1",
    "status": "ready_for_complete",
    "currency": "USD",
    "line_items": [],
    "totals": [{"type": "subtotal", "amount": 100}, {"type": "total", "amount": 100}],
}
print(ucp.read_checkout(reply))  # (None, why): not a checkout
checkout, why = ucp.read_checkout({**reply, "links": [{"type": "terms_of_service", "url": "https://shop.example/terms"}]})
print(type(checkout).__name__, checkout.status, why)  # ucp-sdk's Checkout
```
<!-- /example:rails-ucp-read -->

It prints:

```text
(None, 'links: missing')
Checkout ready_for_complete None
```

- **UCP's version.** Provo reads [UCP](https://ucp.dev) 2026-08-25, through `ucp-sdk` 0.5.0. A checkout status that SDK doesn't declare can't say whether the order was placed, so after `complete` it is `settlement_unknown`.
- **Stripe's handler.** Stripe's rules for its shared payment tokens, including its minimum charge, are in [Paying a checkout through Stripe](acp.md#paying-a-checkout-through-stripe-acp-and-ucp).
- **Not supported:** UCP's A2A binding and the embedded checkout. Request signatures over MCP aren't recorded, because they are on the HTTP requests under the MCP SDK.

## Testing against UCP

- **With no money:** use a business's own test endpoint. Stripe's shared payment tokens work in test mode, between two sandboxes. The agent's sandbox issues the token, and the business's sandbox charges it ([Paying a checkout through Stripe](acp.md#paying-a-checkout-through-stripe-acp-and-ucp)).
- **Provo's own tests** pay a stand-in business that answers as UCP's REST and MCP bindings say. They run offline, as this page's examples do, with a stand-in for Stripe that makes up its tokens. The live tests, run only on request, use real test-mode tokens. See [Tests](../contributing.md#tests), and the keys in [Setting up testnets and keys](../testnets.md).
