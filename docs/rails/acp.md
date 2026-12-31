# ACP (`linkhash.provo.rails.acp`)

ACP, the Agentic Commerce Protocol, is a merchant's checkout. It works in three steps:

1. The agent opens a checkout session.
2. The merchant prices it, with tax, shipping and discounts included.
3. The agent completes the session with a payment token.

Use ACP when the merchant you pay serves ACP's checkout endpoints. The payment token comes from one of two places:

- **Your payment provider's delegated token.** This is ACP's Delegated Payment (`delegate_payment`). The token may charge this session once, for at most its total.
- **A Stripe shared payment token** from your own Stripe account, when the merchant charges through Stripe. You need no payment provider of your own. See [Paying a checkout through Stripe](#paying-a-checkout-through-stripe-acp-and-ucp).

Provo signs one receipt for each session you complete or cancel, and links it to your previous receipt ([How it works](../concepts.md)).

ACP has no client SDK. You, or `pay()`, call the merchant's endpoints with your own httpx client. Provo reads those calls as ACP's spec, version 2026-04-17, defines them.

**ACP's spec is authoritative for ACP itself.** It lives at [agenticcommerce.dev](https://www.agenticcommerce.dev) and in the [agentic-commerce-protocol](https://github.com/agentic-commerce-protocol/agentic-commerce-protocol) repository. For Stripe's shared payment tokens, [Stripe's agentic commerce docs](https://docs.stripe.com/agentic-commerce) are authoritative.

This page shows where Provo fits around a checkout's calls. Its examples are one way to make those calls, so check them against the spec.

## Install

```bash
pip install "httpx>=0.28"     # every ACP call goes through your httpx client
pip install "stripe==17.0.0"  # only for Stripe's shared payment tokens
```

Install these beside Provo itself ([Install](../getting-started.md#install)). An ACP payment needs no other rail's SDK.

## Pay with `pay()`

`provo.quote()` opens a checkout session and quotes it. `provo.pay(q, …)` then pays that session.

`provo.acp(cart=…, credential=…)` says two things:

- `cart` is what to open, in the form ACP's create call takes. ACP requires `line_items`, `currency` and `capabilities` (what your agent supports, which may be `{}`).
- `credential` is how to get the token. It is a step of yours, called a credential step.

Here the step is `acp.delegate_payment`, which gets your payment provider's delegated token:

<!-- example:rails-acp-pay -->
```python
import json
import os
from pathlib import Path

import httpx

from linkhash import provo
from linkhash.provo import LocalSigner
from linkhash.provo.rails import acp

signer = LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"]))
shop = acp.attach(signer, httpx.Client(), policy=provo.NO_POLICY)  # to any merchant: pay() names its endpoint
psp = acp.attach(signer, httpx.Client(base_url="https://psp.example"), policy=provo.NO_POLICY)  # your payment provider: attached too
# both clients take part in one payment: attach them with the same policy. If they differ, every policy of both
# decides it, and a warning says so (Your own limits: when one payment uses two clients)

saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []

card = {  # the card to delegate, as ACP's delegate_payment takes it: its number is never recorded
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
step = acp.delegate_payment(
    psp,
    payment_method=card,
    merchant_id="fare-shop",
    risk_signals=[{"type": "card_testing", "score": 1, "action": "authorized"}],  # your own assessment
    metadata={},
    payment_data={"handler_id": "card_tokenized"},  # the session's payment handler; its only one is named for you
)
cart = {"line_items": [{"id": "fares", "quantity": 1}], "currency": "usd", "capabilities": {}}
q = provo.quote("https://shop.example/acp", rails=[shop], options=provo.acp(cart=cart, credential=step))
print(q.status.value, q.offer["amount"], q.checkout)  # opens the session: its total is the offer

p = provo.pay(
    q,  # that session, read again, then completed: its total now is what your policies decide
    rails=[shop],
    agent_name="trip-agent",
    idempotency_key=f"trip-{len(receipts) + 1}",
    prev_hash=receipts[-1]["receiptHash"] if receipts else None,
)
with saved.open("a") as f:
    f.write(json.dumps(p.receipt.to_dict()) + "\n")
print(p.receipt.status, p.checkout["status"], p.receipt.to_dict()["intent"]["maxMoney"])
```
<!-- /example:rails-acp-pay -->

It prints:

```text
offered {'amount': '0.01', 'currency': 'USD'} cs_1
settled completed {'amount': '0.01', 'currency': 'USD'}
```

What `pay()` does, in its own `payment()` block:

1. It opens the session from `cart=`. When it pays a quote, it reads the quote's session again instead. The session's total, as it is now, is what your policies decide.
2. It gives the session to your credential step, which returns the `payment_data` that ACP's complete call takes.
3. It completes the session. It hands back the receipt (`p.receipt`), the reply (`p.response`) and the session (`p.checkout`). When something ended the payment, it also hands back the error (`p.error`).

`pay(url, …, options=provo.acp(cart=…, credential=…))` does the same in one call, with no quote first.

**The credential step** is one of these:

| Step | When | What it gives `complete` |
|---|---|---|
| `acp.delegate_payment(psp, payment_method=…, merchant_id=…)` | Your payment provider serves ACP's Delegated Payment | `{"instrument": {"type": "card", "credential": {"type": "spt", "token": …}}}`, with the payment handler's `handler_id`. The token comes from your provider's `/agentic_commerce/delegate_payment`. It may charge this session once (`reason: one_time`), for at most its total. `limit=` caps it lower, in minor units. It lasts 900 seconds unless `expires_in=` says otherwise |
| `acp.issue_shared_payment_token(shop, key=…, payment_method="pm_…", merchant="profile_…")` | The merchant charges through Stripe | The same shape, with a Stripe shared payment token ([Paying a checkout through Stripe](#paying-a-checkout-through-stripe-acp-and-ucp)) |
| Any function of yours | Anything else | Takes the session (a dict), returns complete's `payment_data` |

`acp.delegate_payment` takes the client you attached for your provider, `psp` above.

- **The allowance it asks for** becomes the receipt's `intent.maxMoney`. Your policies decide that allowance before it is asked for.
- **What else it sends.** Extra fields you add go in the request. ACP requires `risk_signals=` and `metadata=`; `billing_address=` is optional. `headers=` go with it, such as your provider's API key. `payment_data=` goes beside the instrument. ACP requires a `handler_id` there, the id of one of the session's `capabilities.payment.handlers`. When the session has only one, Provo names it. When it has several, you choose.
- **It sends a card's details,** so it is always your code, never a setting. It logs a warning each time, because Provo can't tell from a card's details whether the card is locked to a merchant ([Cards](cards.md)).

## From a config

With `provo.setup()`, the config's `acp` section makes the client and attaches it. The agent's Stripe account (`stripe.shared_payment_tokens`) is the credential step. `provo.acp(cart=…, merchant="profile_…")` names the merchant's Stripe profile, and each session's token is issued to that profile.

<!-- example:rails-acp-setup -->
```python
import json
from pathlib import Path

from linkhash import provo

rails = provo.setup(
    {
        "agent": {"name": "trip-agent", "receipt_signing_key": {"env": "PROVO_AGENT_SEED"}},
        "acp": {"max_amount_per_payment": {"USD": "100", "default": "100"}},
        "stripe": {
            "secret_key": {"env": "STRIPE_TEST_KEY"},
            "shared_payment_tokens": {"payment_method_id": "pm_card_visa"},  # the agent's Stripe account pays
        },
    },
    policy=provo.NO_POLICY,  # none here, said outright (Your own limits)
)

saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []

cart = {"line_items": [{"id": "fares", "quantity": 1}], "currency": "usd", "capabilities": {}}
p = provo.pay(
    "https://shop.example/acp",
    rails=rails,
    options=provo.acp(cart=cart, merchant="profile_fare_shop"),  # the merchant's Stripe profile
    idempotency_key=f"trip-{len(receipts) + 1}",
    prev_hash=receipts[-1]["receiptHash"] if receipts else None,
)
with saved.open("a") as f:
    f.write(json.dumps(p.receipt.to_dict()) + "\n")
print(p.receipt.status, p.receipt.to_dict()["intent"]["maxMoney"])
```
<!-- /example:rails-acp-setup -->

It prints:

```text
settled {'amount': '0.01', 'currency': 'USD'}
```

The same config as a file is `provo.json` ([The config: `provo.setup()`](../getting-started.md#the-config-provosetup)).

- **`acp.max_amount_per_payment`** is ACP's own cap per payment, per currency, with `"default"` for the other currencies. When the config gives none, the cap is 100, and each use of it is logged. A session over the cap is refused before any token is asked for.
- **Your own step still works,** and takes the config's place: `provo.acp(cart=…, credential=acp.delegate_payment(…))`.

## The building block: `attach()` and `payment()`

`pay()` is built on two pieces you can use yourself, to make ACP's calls your own way.

1. `attach(signer, http, policy=…)` adds event hooks to your httpx client (`httpx.Client` or `httpx.AsyncClient`) and returns it. The policy decides every payment made through that client. `policy=` is required, so give `NO_POLICY` to pay with none. Attach every client you check out through: the merchant's, and your payment provider's.
2. Make the calls inside a `payment()` block. The block watches them and sets `p.receipt` when it ends.

<!-- example:rails-acp -->
```python
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from linkhash.provo import NO_POLICY, LocalSigner, payment
from linkhash.provo.rails.acp import attach

signer = LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"]))
shop = attach(signer, httpx.Client(base_url="https://shop.example/acp"), policy=NO_POLICY)  # the merchant
psp = attach(signer, httpx.Client(base_url="https://psp.example"), policy=NO_POLICY)  # its payment provider: attached too

saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []

card = {  # the card to delegate, sent to your provider: its number is never recorded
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

with payment(
    agent_name="trip-agent",
    idempotency_key=f"trip-{len(receipts) + 1}",
    prev_hash=receipts[-1]["receiptHash"] if receipts else None,
) as p:
    cart = {"line_items": [{"id": "fares", "quantity": 1}], "currency": "usd", "capabilities": {}}
    session = shop.post("/checkout_sessions", json=cart).json()
    total = next(t["amount"] for t in session["totals"] if t["type"] == "total")
    token = psp.post(
        "/agentic_commerce/delegate_payment",
        json={
            "payment_method": card,
            "allowance": {
                "reason": "one_time",
                "max_amount": total,  # the most the token can charge: this becomes intent.maxMoney
                "currency": session["currency"],
                "checkout_session_id": session["id"],
                "merchant_id": "fare-shop",
                "expires_at": (datetime.now(UTC) + timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
            "risk_signals": [{"type": "card_testing", "score": 1, "action": "authorized"}],
            "metadata": {},
        },
    ).json()["id"]
    instrument = {"type": "card", "credential": {"type": "spt", "token": token}}
    shop.post(
        f"/checkout_sessions/{session['id']}/complete",
        json={"payment_data": {"handler_id": "card_tokenized", "instrument": instrument}},
    )

with saved.open("a") as f:
    f.write(json.dumps(p.receipt.to_dict()) + "\n")
print(p.receipt.to_dict()["railDetail"]["rail"], p.receipt.status)
```
<!-- /example:rails-acp -->

It prints `acp settled`.

- **Fetch the session inside the block, before `complete`.** Create, update or fetch it there, so Provo knows its total before anything is paid. Under a policy this is required. Without the total, `complete` is refused before it is sent.
- **Where it's decided.** When you ask your provider for an allowance, your policies decide at that request, on its `max_amount`. Otherwise they decide at `complete`, on the session's total. ACP's own cap (`attach(…, max_amount_per_payment=…)`) is checked at the same points.
- **The offer** is the total of the session that `complete` is for, as the block last fetched it. That is what your policies check. If the block fetched no session, the offer comes from `complete`'s reply.
- **`intent.maxMoney`** is the delegated allowance's `max_amount` when the block asked for one. Otherwise it is the total.
- **The idempotency key.** ACP requires an `Idempotency-Key` on every `POST`. If your request has none, Provo adds one. On `complete` and `cancel` it is the block's idempotency key, so a retry with the same key can't charge twice. On the others it is a new one each time, so two sessions opened with the same cart are two sessions.
- **The API version.** ACP requires an `API-Version` on every request. If yours has none, Provo adds `2026-04-17`, the version it reads, on a client you attached and in `resolve()`. For a merchant on another version, set the header on your client.
- **Your merchant's credentials.** ACP requires `Authorization: Bearer …` on every request. That is between you and the merchant, so set it on your client: `httpx.Client(headers={"Authorization": …})`.
- **One payment per block.** After a `complete`, another `complete` or a `cancel` in the same block isn't sent (`provo.OnePaymentPerBlock`). After a `cancel`, a `complete` is still sent, and can charge. A `complete` with no block open isn't sent either (`provo.NoPaymentBlock`).
- **No receipt without a payment.** A block with no `complete` or `cancel` gives no receipt, since browsing isn't paying. An allowance your policies or the cap stop is the exception. It gives a receipt: `policy_blocked` when refused, `pending` when a person must approve it, `failed` when the policy engine can't answer. Calls outside a block make none either, and a `complete` there isn't sent.

## What the receipt records

`railDetail` holds what ACP said. The first example's receipt ([Pay with `pay()`](#pay-with-pay)) has:

```json
{
  "rail": "acp",
  "sessionId": "cs_1",
  "sessionUrl": "https://shop.example/acp/checkout_sessions/cs_1",
  "sessionStatus": "completed",
  "orderId": "ord_1",
  "orderStatus": "confirmed",
  "currency": "usd",
  "totalMinor": 1,
  "httpStatus": 200,
  "idempotencyKey": "trip-1",
  "paymentMethodType": "card",
  "paymentMethodBrand": "visa",
  "paymentMethodLast4": "4242",
  "allowanceMaxMinor": 1,
  "allowanceCurrency": "usd",
  "allowanceMerchantId": "fare-shop",
  "allowanceSessionId": "cs_1",
  "allowanceExpiresAt": "2026-11-14T12:15:00Z"
}
```

- **Recorded:** the session and its order, the total in minor units, the allowance you delegated, and the payment method's display fields (`display_brand`, `display_last4`) as you sent them to your provider.
- **Never recorded:** the payment token, the card's number or expiry, and buyer details.
- **On a refusal:** the merchant's `type`, `code` and `message` (`errorType`, `errorCode`), or the session's error message (`messageCode`).
- **A replayed reply** (`Idempotent-Replayed: true`) sets `idempotentReplay`.

## Outcomes

| What `complete` returned | Receipt |
|---|---|
| The session `completed`, with an order | `settled`: the order id and the session total (the amount decided, when the reply gives no total or names another currency); `reversible_window` (cards) |
| `authentication_required`, `requires_escalation`, or a `requires_3ds` message | `pending` (payer action: 3-D Secure or a handoff to the buyer) |
| `complete_in_progress`, `in_progress`, `pending_approval` | `pending` (`counterparty`: the merchant hasn't finished, or approved it, yet). It counts toward your spending limits until it's resolved |
| An error message (`payment_declined`, `out_of_stock`, …), `canceled`, `expired`, or a `4xx` error other than those below | `failed`: nothing was charged. A decline of a total over the allowance you delegated is `limit_exceeded` |
| After `complete`, a status ACP's spec (2026-04-17) doesn't define, or `completed` with no order, or with no total when the offer's amount isn't known either | `settlement_unknown`: Provo can't tell whether the order was placed, so `resolve()` asks the merchant again |
| No connection: `complete` raised `httpx.ConnectError` (or `ConnectTimeout`, `PoolTimeout`, `ProxyError`, `UnsupportedProtocol`) out of the block, or inside `pay()` or `apay()` | `failed` (`rail_unavailable`, retry with the same key): it never reached the merchant |
| A `5xx`, any `409` (such as `idempotency_in_flight`), a `4xx` whose `type` is `processing_error` or `service_unavailable`, no reply, or a `2xx` whose body isn't a session, or can't be read | `settlement_unknown`: it may have charged |
| `cancel`, answered with the session `canceled` | `cancelled` |
| `cancel`, answered otherwise: an error, or a session that isn't `canceled`, such as one whose order was already placed | `failed` (`validation_failed`): the merchant didn't confirm the cancel. The receipt of the `complete` says what was paid |

A connection error you catch inside a block of your own can't be told apart from a lost reply, so let it leave the block.

## Quote, cancel and resolve

**Quoting.** `acp.quote(http, session_id)`, or `await acp.aquote(...)`, fetches a session as it is now.

- When the session is ready to pay (`ready_for_payment`), its total is the offer. The offer is checked against the policy the client was attached with, and nothing is held.
- When the session is closed (completed, canceled, expired) or not ready, the quote is `unavailable` and says why.
- A quote makes no receipt.

**The price is the checkout.** ACP has no call that only asks a price. The total exists only on a session, and paying means completing that session. So if your agent opens a session first to see the price, pay *that* session.

- `pay(q, …)` does this for you.
- With the building block, fetch the session again inside the block (`GET /checkout_sessions/{id}`), since its total may have changed, and complete it.
- A new session is priced again, and the price may differ.

**Cancel** a session you won't pay (`POST /checkout_sessions/{id}/cancel`) rather than leave it open, since the merchant may be holding stock for it. Inside a `payment()` block, a cancel makes a `cancelled` receipt. Outside one, nothing is recorded. Here the agent looks at a session's price and turns it down:

<!-- example:rails-acp-cancel -->
```python
import json
import os
from pathlib import Path

import httpx

from linkhash.provo import NO_POLICY, LocalSigner, payment
from linkhash.provo.rails import acp

signer = LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"]))
shop = acp.attach(signer, httpx.Client(base_url="https://shop.example/acp"), policy=NO_POLICY)

saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []

cart = {"line_items": [{"id": "fares", "quantity": 1}], "currency": "usd", "capabilities": {}}
session = shop.post("/checkout_sessions", json=cart).json()  # no block
q = acp.quote(shop, session["id"])  # the session as it is now: nothing paid, no receipt
print(q.status.value, q.offer["amount"])

with payment(
    agent_name="trip-agent",
    idempotency_key=f"trip-{len(receipts) + 1}",
    prev_hash=receipts[-1]["receiptHash"] if receipts else None,
) as p:
    shop.post(f"/checkout_sessions/{session['id']}/cancel")  # turned down: the merchant can release its stock
with saved.open("a") as f:
    f.write(json.dumps(p.receipt.to_dict()) + "\n")
print(p.receipt.status)
```
<!-- /example:rails-acp-cancel -->

It prints:

```text
offered {'amount': '0.01', 'currency': 'USD'}
cancelled
```

**Resolving.** A `pending` or `settlement_unknown` receipt is open, which means the merchant hasn't said how the payment ended. `resolve(receipt, prev_hash=…, signer=…, http=client)` fetches the session again. With an `AsyncClient`, use `await aresolve(...)`.

- Once the session is `completed`, `canceled` or `expired`, `resolve()` returns a new receipt that resolves the open one, linked after `prev_hash`.
- While the session is still open, or the merchant can't be reached, it returns `None`. Ask again later.
- It never pays again.

Here the last receipt is open, because the merchant answered `complete` with a `500`. The merchant has placed the order since:

<!-- example:rails-acp-resolve -->
```python
import json
import os
from pathlib import Path

import httpx

from linkhash.provo import LocalSigner
from linkhash.provo.rails.acp import resolve

signer = LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"]))
saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()]

last = receipts[-1]
print(last["outcome"]["status"])
with httpx.Client() as http:  # yours, with your merchant auth: it GETs the receipt's sessionUrl
    r = resolve(last, prev_hash=last["receiptHash"], signer=signer, http=http)
if r is None:
    print("still open: ask again later")
else:
    with saved.open("a") as f:
        f.write(json.dumps(r.to_dict()) + "\n")
    d = r.to_dict()
    print(r.status, d["railReference"], d["railDetail"]["resolvesVia"])
```
<!-- /example:rails-acp-resolve -->

It prints:

```text
settlement_unknown
settled ord_1 merchant_query
```

## What to know

- **`delegate_payment` is your payment provider's endpoint,** not the merchant's. It is ACP's Delegated Payment. Attach the client you send it on, so the allowance is decided and recorded.
- **ACP's spec, not an SDK.** Provo reads [ACP's spec](https://github.com/agentic-commerce-protocol/agentic-commerce-protocol), version 2026-04-17. A session status or error message the spec doesn't define is read as a default. After `complete`, an unknown status is `settlement_unknown`. An unknown error message is `failed` · `validation_failed`.
- **Store credit isn't money back.** `money_back()` lists an order adjustment of type `credit`, but it is never `final`, since it is value at the merchant, not money returned to the payer.
- **The merchant's payment provider comes first** when you pay with a Stripe token. See [Paying a checkout through Stripe](#paying-a-checkout-through-stripe-acp-and-ucp).

## Testing against ACP

- **With no money:** use a merchant's own test endpoint. Stripe's shared payment tokens work in test mode, between two sandboxes. The agent's sandbox issues the token, and the merchant's sandbox charges it ([Paying a checkout through Stripe](#paying-a-checkout-through-stripe-acp-and-ucp)).
- **Provo's own tests** pay a stand-in merchant that answers as ACP's spec says. They run offline, as this page's examples do, with a stand-in for Stripe that makes up its tokens. The live tests, run only on request, use real test-mode tokens. See [Tests](../contributing.md#tests), and the keys in [Setting up testnets and keys](../testnets.md).

## Paying a checkout through Stripe: ACP and UCP

A checkout can be paid through your own Stripe account, with no payment provider of your own. Your account issues a Stripe shared payment token for each checkout, and the merchant charges it.

Both checkout rails can do this: ACP, and UCP through Stripe's payment handler (`com.stripe.payments`). This section holds Stripe's rules for both. It needs stripe-python (`pip install "stripe==17.0.0"`).

`acp.issue_shared_payment_token(shop, key=…, payment_method="pm_…", merchant="profile_…")` is a credential step that issues one token for each checkout session:

- **From and to.** The token is issued from a PaymentMethod on your account to the merchant's Stripe profile (`profile_…`). `key` is your Stripe secret or restricted key.
- **How much.** At most the session's total. `limit=` caps it lower, in minor units. The policy the client was attached with decides that limit before the token is issued, as it decides a delegated allowance. The limit becomes the receipt's `intent.maxMoney`. The token itself is never recorded.
- **How long.** `expires_in` seconds, 900 unless you say otherwise, rounded up to the whole minute. Issued through LinkHash's hosted vault, which is in early access ([join the waitlist](https://www.linkhash.ai/#join)), it never lasts past the policy engine's approval, rounded up the same way.
- **What it answers.** It returns complete's `payment_data`, `{"instrument": {"type": "card", "credential": {"type": "spt", "token": "spt_…"}}}`, with the other fields of `payment_data=` beside it. Provo adds the `handler_id` ACP requires when the session has one handler that is Stripe's. If it has several, give yours in `payment_data=`. `base_url=` points it at Stripe's API somewhere else, such as a stand-in.
- **On UCP.** `ucp.issue_shared_payment_token` does the same for Stripe's handler. It issues to the profile the checkout's handler names, and returns the instrument's credential ([UCP](ucp.md)).

**It is used only where the merchant's provider is Stripe.** The merchant's choice comes first, as the protocols have it.

- An ACP session names its payment handlers (`capabilities.payment.handlers`). Each names the provider (`psp`) whose `delegate_payment` the agent calls for it.
- A UCP checkout lists the handlers it takes (`ucp.payment_handlers`).
- An ACP session whose providers don't include `stripe` is refused before any token is issued. So is a UCP checkout that doesn't list `com.stripe.payments`. The error is `provo.NotTaken`, a `ValueError` that names what the merchant takes, and `pay()` moves on to your next option.
- A session or checkout that names no provider leaves the choice to the agent.

Pay the other merchants through their own provider, with a step of yours. `acp.providers(session)` names an ACP session's providers, in the session's order, so one step can choose for each session:

<!-- example:rails-acp-stripe -->
```python
import json
import os
from pathlib import Path

import httpx

from linkhash import provo
from linkhash.provo import LocalSigner
from linkhash.provo.rails import acp

signer = LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"]))
shop = acp.attach(signer, httpx.Client(), policy=provo.NO_POLICY)
psp = acp.attach(signer, httpx.Client(base_url="https://psp.example"), policy=provo.NO_POLICY)  # your own provider, for the others

stripe_token = acp.issue_shared_payment_token(
    shop, key=os.environ["STRIPE_TEST_KEY"], payment_method="pm_card_visa", merchant="profile_fare_shop"
)
card = {  # the card to delegate, sent to your provider: its number is never recorded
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
risk = [{"type": "card_testing", "score": 1, "action": "authorized"}]  # your own assessment
delegate = acp.delegate_payment(psp, payment_method=card, merchant_id="fare-shop", risk_signals=risk, metadata={})


def step(session):  # the merchant's provider first: Stripe's token where it's Stripe, or it names none
    named = acp.providers(session)
    return stripe_token(session) if not named or "stripe" in named else delegate(session)


saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []

cart = {"line_items": [{"id": "fares", "quantity": 1}], "currency": "usd", "capabilities": {}}
p = provo.pay(
    "https://shop.example/acp",
    rails=[shop],
    agent_name="trip-agent",
    idempotency_key=f"trip-{len(receipts) + 1}",
    prev_hash=receipts[-1]["receiptHash"] if receipts else None,
    options=provo.acp(cart=cart, credential=step),
)
with saved.open("a") as f:
    f.write(json.dumps(p.receipt.to_dict()) + "\n")
print(p.receipt.status, p.receipt.to_dict()["railDetail"]["allowanceMerchantId"])
```
<!-- /example:rails-acp-stripe -->

It prints:

```text
settled profile_fare_shop
```

From a config, the agent's Stripe account (`stripe.shared_payment_tokens`) is this step. See [From a config](#from-a-config).

**How the token is issued.** Provo calls Stripe's Shared Payment Issued Tokens API, which is a preview (`Stripe-Version: 2026-09-30.preview`). It calls it with stripe-python, Stripe's own SDK, through `StripeClient.raw_request()`, since the SDK has no typed method for the preview yet.

- **Each token gets a client of its own** with your key, closed once the token is issued. Provo never uses the checkout's client for it, because that client's request signatures or API keys are the merchant's.
- **Stripe's refusals** come back as stripe-python's errors in `p.error`, and the checkout isn't completed. `stripe.InvalidRequestError` carries Stripe's message. `stripe.APIConnectionError` means Stripe's answer never arrived.
- **The merchant charges the token** with a PaymentIntent (`payment_method_data[shared_payment_granted_token]`), using its own key.

**Stripe's shared payment tokens: what to know.** These are Stripe's rules, not Provo's, as Stripe's sandboxes behave at the preview API version above. [Stripe's docs](https://docs.stripe.com/agentic-commerce) are authoritative.

- **Two accounts.** The account that issues a token needs a Stripe profile of its own (Dashboard, Profiles). Without one, Stripe answers "This API key does not correspond to an Stripe profile".
- **Not to itself.** An account can't issue a token to its own profile ("the same as the counterparty"). So the agent and the merchant are two Stripe accounts, which means two sandboxes in test mode.
- **Profile ids.** A profile is made in the Dashboard, not through the API, and the API doesn't name an account's own profile. The merchant gives you its `profile_…` id. A handle such as `@name` is refused as "not a valid network ID".
- **One charge.** The token's id (`spt_…`) is the same on both sides. One successful charge uses it up, even below its limit, and a second charge is refused. A declined charge, or one over the limit, leaves the token active until it expires.
- **After the charge.** A refund doesn't change the token's `usage_details.amount_captured`. A used-up token can't be revoked.
- **Amounts.** `usage_limits[max_amount]` is in minor units.
- **Stripe's minimum charge.** A merchant charging through Stripe, such as an ACP shop or a UCP business with Stripe's handler, can't charge less than 0.50 USD. Stripe refuses with `amount_too_small`, in test mode too, and the receipt is `failed`. Issuing cards have no such minimum: a card can be charged a cent.
- **Test mode.** A token from `pm_card_visa` is charged. One from `pm_card_chargeDeclined` is declined when the merchant charges it.
- **Idempotency keys.** The token API takes an `Idempotency-Key`. The same request with the same key gets back the token already issued. The same key with other parameters is refused with Stripe's idempotency error.
- **Provo's key for each token request** includes a hash of the request ([Your idempotency keys](../your-chain.md#your-idempotency-keys)). Provo also rounds the token's expiry up to the minute, so a retry within that minute is the same request.
