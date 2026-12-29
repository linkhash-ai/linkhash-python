# Cards (`linkhash.provo.rails.card`)

**Use a card for a merchant with no agent protocol.** That is a site that takes card payments at its own checkout, with no 402 payment ([x402](x402.md), [MPP](mpp.md)) and no agent checkout ([ACP](acp.md), [UCP](ucp.md)). Your agent pays with a virtual card it was issued. Provo writes the receipt from what the card's issuer says happened.

The card rail has one adapter per issuer. The adapters share everything but the issuer's own calls:

| | Stripe Issuing | Lithic |
|---|---|---|
| Module | `linkhash.provo.rails.card.stripe` | `linkhash.provo.rails.card.lithic` |
| Your client | `stripe.StripeClient` | `lithic.Lithic` |
| A card's id | `ic_…` | a UUID (its token) |
| Its test mode | test mode, where Stripe's test helpers play the merchant | the sandbox, where Lithic's simulations play the merchant |

Everything else is the same at both issuers: `attach`, `paying_with`, `issue` / `use` / `cancel`, `resolve`, `money_back`, the outcomes, and the receipt checks (`linkhash.provo.rails.card.CardChecks`). Receipts say `"rail": "card"` at either issuer, and name the issuer in `railDetail.issuer` (`"stripe"` or `"lithic"`). So one chain can mix both.

**This page shows how Provo fits each issuer's cards.** For the issuers themselves, their own docs are authoritative. That covers their cards, limits, rules, declines and test modes.

- Stripe Issuing: [Stripe Issuing's docs](https://docs.stripe.com/issuing), with [stripe-python](https://github.com/stripe/stripe-python).
- Lithic: [Lithic's docs](https://docs.lithic.com), with [lithic-python](https://github.com/lithic-com/lithic-python).

The examples' issuer steps, such as issuing a card, locking it, or a test charge, are one way to do each. Check them against the issuer's docs. Each issuer's "what to know" list below says how its SDK and its test mode behave, with a link to where the issuer says more.

**How a card payment works:**

1. **Your agent issues its own cards** at your issuer, and sets their limits: how much, how often, where.
2. **It tells Provo which card pays,** with `provo.card(card_id, …)`, or with `cards.paying_with(card_id)` in a block. Provo reads the card. It must be active, and its smallest spending limit is the most this purchase can charge. A Stripe limit for some merchant categories only isn't counted. Your policy decides at that limit, before the card is handed over.
3. **Your agent hands the card to the merchant** at the merchant's own checkout. That is your code, in your `charge` step.
4. **When the payment ends,** Provo reads from the issuer the card's charges made during the payment, and signs the receipt.

**Provo only reads.** As on the other rails, it watches the client you pay through and never pays itself. It reads the card, its limits and locks, and its charges. When you look them up, it also reads the card's refunds and disputes.

So the client you attach can use a read-only key, while your agent issues cards with its own key. At Stripe, that is a [restricted key](https://docs.stripe.com/keys#limit-access) with read access to Issuing. If you'd rather Provo issued and limited the cards for you, you can attach with a key that writes ([Letting Provo issue the card](#letting-provo-issue-the-card)).

**A card can't ask the price.** Unlike a 402 or a checkout, a card gets no answer from the merchant before it is charged. So the card's limit stands in for the price. The limit is the most the purchase can charge, and it is what your policy checks. Set one on each card, as tight as the purchase.

## Install

Install Provo and your issuer's SDK, and nothing else:

```bash
pip install linkhash-provo      # Provo
pip install "stripe==17.0.0"    # cards through Stripe Issuing
pip install "lithic==0.135.0"   # cards through Lithic
```

Install only the issuer you use. [Pinned SDK versions](../reference.md#pinned-sdk-versions) says why each SDK is pinned exactly.

## Pay with a card: `pay()`

`provo.pay(url, rails=[cards], options=provo.card(card_id, charge=…))` pays one purchase. It names the card, then calls your `charge` step, which hands the card to the merchant. The card's charges during the call become the receipt.

Here the agent issues a Stripe card limited to this purchase, then pays with it. In Stripe test mode, Stripe's test helpers play the merchant, with an authorization and then a capture. In production the merchant does that, not your code.

<!-- example:rails-card-pay -->
```python
import json
import os
from pathlib import Path

from stripe import StripeClient

from linkhash import provo
from linkhash.provo import LocalSigner
from linkhash.provo.rails.card import stripe as card

stripe = StripeClient(os.environ["STRIPE_TEST_KEY"])  # a test-mode key, with Issuing on
cards = card.attach(LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"])), stripe, policy=provo.NO_POLICY)  # Provo only reads through it

saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []
key = f"trip-{len(receipts) + 1}"

issued = stripe.v1.issuing.cards.create(  # your agent's own step: a card for this purchase, limited to 0.01 USD
    params={
        "cardholder": os.environ["STRIPE_CARDHOLDER"],
        "currency": "usd",
        "type": "virtual",
        "status": "active",
        "spending_controls": {"spending_limits": [{"amount": 1, "interval": "all_time"}]},
    },
    options={"idempotency_key": f"card-{key}"},  # a retry gets the same card
)

def charge(card_id):  # the merchant charges the card (test mode: Stripe's test helpers do it)
    auth = stripe.v1.test_helpers.issuing.authorizations.create(params={"card": card_id, "amount": 1})
    return stripe.v1.test_helpers.issuing.authorizations.capture(auth.id)

p = provo.pay(
    "https://faredata.example/checkout",
    rails=[cards],
    options=provo.card(issued.id, charge=charge, merchant="Fare Data Ltd"),
    agent_name="trip-agent",
    idempotency_key=key,
    prev_hash=receipts[-1]["receiptHash"] if receipts else None,
)
with saved.open("a") as f:
    f.write(json.dumps(p.receipt.to_dict()) + "\n")
print(p.receipt.to_dict()["railDetail"]["rail"], p.receipt.status)
```
<!-- /example:rails-card-pay -->

What `provo.card(…)` takes:

- **`card`:** the card that pays, by its id at your issuer. Or a list of the cards that may pay, tried one by one, the most locked first ([Lock each card to its vendor](#lock-each-card-to-its-vendor)).
- **`charge`:** your step, which hands the card to the merchant. It is given the card's id. With `limit=`, it is given the card Provo issued, with its number and CVC. What it returns is `p.response`. If it raises, the card's charges are still the receipt.
- **`merchant`:** who you pay, for the receipt's `intent.to.name`. Without it, the name is the URL.
- **`limit`,** a `Money`. Provo first limits the card to this purchase. With no card named, it issues one for the purchase. This needs an attach that writes ([Letting Provo issue the card](#letting-provo-issue-the-card)).
- **`keep_open`:** for a merchant that charges later, such as a hotel's hold. A payment with no charge yet is then `pending`, not `cancelled`.

And what `pay()` adds:

- **`url` is the merchant's** checkout or site. It becomes the receipt's `intent.to.url`, which a policy's `merchant_allowlist` matches ([Your own limits](../limits.md)).
- **A policy decides at the card's limit,** before the card is handed over. A card with no limit can't be checked, so a policy refuses it. A refusal raises `provo.PolicyBlocked`, and its `policy_blocked` receipt is `e.payment.receipt`.
- **Your other options** go in the same list, in your order. `options=["x402", provo.card(card_id, charge=…)]` tries x402 first, then the card ([Pay on any rail](../getting-started.md#pay-on-any-rail)).
- **Cards are sync.** Use `provo.pay`, not `apay`, which refuses a card with `TypeError`. From asyncio, pay on a thread, so the event loop isn't held while the issuer and the policy answer: `await asyncio.to_thread(provo.pay, url, rails=…, options=provo.card(…), …)`.

With Lithic, attach your `lithic.Lithic` client instead, with `linkhash.provo.rails.card.lithic.attach`, and pay the same way. [Lithic's own part](#lithics-own-part) has an example.

## Lock each card to its vendor

**Lock every card to its vendor, as tightly as your issuer allows, before you hand it to Provo.** Do it for every card and virtual card.

Provo pays with the card you name, and checks only what the card itself says: that it is active, and its limit. The merchant you name goes on the receipt and into your policy's merchant allowlist. It never goes onto the card, and a card's number pays anyone who holds it.

So lock each card to pay only the vendor it is for, only this much, and only once. Then a card that leaks, or an agent that goes astray, can't pay anyone else.

How, at each issuer:

| Issuer | Only that vendor | Only this much | Only once |
|---|---|---|---|
| Lithic | A conditional auth rule on the card that declines every merchant but the vendor (`MERCHANT_ID` `IS_NOT_ONE_OF` its ID), then promoted. See the example below, and Lithic's [Conditional Action Rules](https://docs.lithic.com/docs/conditional-action-rules) | `spend_limit` at this purchase's price, with `spend_limit_duration: TRANSACTION` ([Spend Limits](https://docs.lithic.com/docs/spend-limits)) | A `SINGLE_USE` card, or close it after ([Cards](https://docs.lithic.com/docs/cards)) |
| Stripe Issuing | Not on the card, since Stripe's spending controls can't keep a card to one merchant. Approve only the vendor's charges in your [real-time authorizations](https://docs.stripe.com/issuing/controls/real-time-authorizations), which is your `issuing_authorization.request` webhook. Then narrow the rest to the vendor's category (`allowed_categories`) and country (`allowed_merchant_countries`) | `spending_controls.spending_limits` at this purchase's price ([spending controls](https://docs.stripe.com/issuing/controls/spending-controls)) | `lifecycle_controls.cancel_after.payment_count: 1` |

**Provo reads the locks, and refuses nothing for them.** Which vendor a card is locked to is your choice. A card locked to another vendor is declined by its issuer, and the receipt says so (`failed`, `counterparty_rejected`).

- **A card that isn't locked to a merchant is handed over with a warning** in the log, which says how to lock it. That is every Stripe Issuing card, since Stripe can't lock one on the card. It is also a Lithic card with no merchant lock in force, as described below.
- **Of several cards, the most locked one goes first.** Give `provo.card([…])` the cards that may pay. Provo reads each one and tries the active ones, the most locked first, in this order:
  1. a card locked to a merchant;
  2. a single-use card;
  3. the lowest spending limit, with a card that has none going last;
  4. the sooner expiry;
  5. a card narrowed to merchant categories or countries.

  Your order breaks a tie. The cards can be at one issuer or both, with both issuers' clients in `rails=`. A Lithic card locked to a merchant goes before any Stripe Issuing card.
- **The lowest limit goes first, whatever the price.** Provo doesn't check that the lowest limit covers the price, since a card can't ask it. A card whose limit is below the price is declined (`failed`, `limit_exceeded`), and Provo tries the next. Provo converts nothing, so limits in two currencies aren't compared. Across currencies, a limit counts only by being there.
- **Then the next card.** A card can be declined, refused by your policy, or not charged, with nothing moved. It then has its receipt, and Provo logs it and tries the next card in that order.
- **Provo stops** at the first card that pays, or when it can't tell whether money moved. It also stops when your charge step raises with no answer from the merchant, because the next card would go to the same merchant.
- **Each attempt has a receipt of its own,** under the one idempotency key and linked in one chain. Save every receipt in `p.receipts`. An error that ends the call after a card was tried carries the receipts made so far, as `e.payment`. Paying a quote of a list (`provo.pay(q)`) tries its cards the same way.
- **To choose yourself,** give one card. Or give each card its own option, `options=[provo.card(a, …), provo.card(b, …)]`, and Provo tries the options in the order given.

What Provo reads as a lock, at each issuer:

| Issuer | Locked to a merchant | Single use | Narrowed |
|---|---|---|---|
| Lithic | One of three. A conditional rule on the card, in force (active and promoted), with one condition: the merchant's ID or descriptor `IS_NOT_ONE_OF` a list, so it declines every other merchant. A `MERCHANT_LOCK` rule in force. A `MERCHANT_LOCKED` card | A `SINGLE_USE` card | Any other conditional rule in force that declines authorizations by merchant category, country or whether it's domestic, merchant ID, or descriptor |
| Stripe Issuing | Never | `lifecycle_controls.cancel_after.payment_count: 1` | `allowed_categories`, `blocked_categories`, `allowed_merchant_countries` or `blocked_merchant_countries` |

A conditional rule declines only what matches all its conditions. With a second condition, such as an amount, other merchants pass under it. So Provo reads such a rule as narrowing the card, not as a lock. A rule that declines a few merchants (`IS_ONE_OF`) narrows the card too.

**A `MERCHANT_LOCKED` card counts as locked to a merchant as well.**

- lithic-python's `cards.create` describes the type as locked to the first merchant that authorizes the card, so it needs no merchant ID up front. Lithic's [Cards](https://docs.lithic.com/docs/cards) guide doesn't list it.
- At that first charge, Lithic writes a `MERCHANT_LOCK` rule on the card naming the merchant. That is why Provo counts such a rule as a lock too.
- Pay that merchant with the card first. Lithic has a decline reason for a charge anywhere else, `MERCHANT_LOCKED_CARD_ATTEMPTED_ELSEWHERE`. Provo reads it as `failed`, `counterparty_rejected`, then tries the next card in your list.
- Lithic's sandbox doesn't make that decline ([Lithic: what to know](#lithic-what-to-know)).
- To lock a card before any charge, use a conditional rule.

Here the agent has a card for any merchant, with a 20.00 limit. It issues a second card for a 120.00 hotel stay, locked to the hotel with a conditional rule. It gives Provo both, and the locked one pays.

Without the rule in force, the card with the lower limit would have gone first and been declined. The hotel's card would then have paid, on a receipt of its own. Lithic's sandbox plays the merchant:

<!-- example:rails-card-lithic-lock -->
```python
import json
import os
from pathlib import Path

import lithic

from linkhash import provo
from linkhash.provo import LocalSigner
from linkhash.provo.rails.card import lithic as card

lc = lithic.Lithic(api_key=os.environ["LITHIC_SANDBOX_KEY"], environment="sandbox")
cards = card.attach(LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"])), lc, policy=provo.NO_POLICY)  # Provo only reads

saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []
hotel = "HOTEL-4417"  # the hotel's card acceptor ID

# Your agent's own steps (Lithic's docs have the details): a card for this stay, at most 120.00 a charge,
# and a rule that declines every merchant but the hotel.
stay = lc.cards.create(type="VIRTUAL", spend_limit=12000, spend_limit_duration="TRANSACTION", state="OPEN")
rule = lc.auth_rules.v2.create(
    type="CONDITIONAL_ACTION",
    event_stream="AUTHORIZATION",
    entities={"include": [{"type": "CARD", "token": stay.token}]},
    parameters={
        "action": "DECLINE",
        "conditions": [{"attribute": "MERCHANT_ID", "operation": "IS_NOT_ONE_OF", "value": [hotel]}],
    },
)
lc.auth_rules.v2.promote(rule.token)  # a new rule is a draft, which locks nothing, until it's promoted

def charge(token):  # the merchant's side, played by the sandbox: authorize 120.00, then clear it
    pan = lc.cards.retrieve(token).pan
    t = lc.transactions.simulate_authorization(
        amount=12000, descriptor="Example Hotel", pan=pan, mcc="7011", merchant_acceptor_id=hotel
    )
    lc.transactions.simulate_clearing(token=t.token)

p = provo.pay(
    "https://hotel.example/checkout",
    rails=[cards],
    options=provo.card([os.environ["LITHIC_CARD"], stay.token], charge=charge),  # the card for any merchant, and this one
    agent_name="trip-agent",
    idempotency_key=f"trip-{len(receipts) + 1}",
    prev_hash=receipts[-1]["receiptHash"] if receipts else None,
)
with saved.open("a") as f:  # every receipt the call made: a card declined first has one too
    for r in p.receipts:
        f.write(json.dumps(r.to_dict()) + "\n")
paid = p.receipt.to_dict()["railDetail"]["cardId"]
print("the locked card" if paid == stay.token else "the card for any merchant", p.receipt.status)
```
<!-- /example:rails-card-lithic-lock -->

It prints:

```text
the locked card settled
```

With Stripe Issuing, no card is locked to a merchant. Here the agent gives Provo two cards, one of them single-use, and Provo pays with the single-use card.

<!-- example:rails-card-locks -->
```python
import json
import os
from pathlib import Path

from stripe import StripeClient

from linkhash import provo
from linkhash.provo import LocalSigner
from linkhash.provo.rails.card import stripe as card

stripe = StripeClient(os.environ["STRIPE_TEST_KEY"])  # a test-mode key, with Issuing on
cards = card.attach(LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"])), stripe, policy=provo.NO_POLICY)  # Provo only reads through it

saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []
key = f"trip-{len(receipts) + 1}"

def new_card(name, **controls):  # your agent's own step: a card limited to 0.01 USD
    return stripe.v1.issuing.cards.create(
        params={
            "cardholder": os.environ["STRIPE_CARDHOLDER"],
            "currency": "usd",
            "type": "virtual",
            "status": "active",
            "spending_controls": {"spending_limits": [{"amount": 1, "interval": "all_time"}]},
            **controls,
        },
        options={"idempotency_key": f"card-{key}-{name}"},
    )

reusable = new_card("reusable")
once = new_card("once", lifecycle_controls={"cancel_after": {"payment_count": 1}})  # Stripe cancels it after one

def charge(card_id):  # the merchant charges the card (test mode: Stripe's test helpers do it)
    auth = stripe.v1.test_helpers.issuing.authorizations.create(params={"card": card_id, "amount": 1})
    return stripe.v1.test_helpers.issuing.authorizations.capture(auth.id)

p = provo.pay(
    "https://faredata.example/checkout",
    rails=[cards],
    options=provo.card([reusable.id, once.id], charge=charge),  # the cards that may pay: the most locked does
    agent_name="trip-agent",
    idempotency_key=key,
    prev_hash=receipts[-1]["receiptHash"] if receipts else None,
)
with saved.open("a") as f:  # every receipt the call made: a card declined first has one too
    for r in p.receipts:
        f.write(json.dumps(r.to_dict()) + "\n")
paid = p.receipt.to_dict()["railDetail"]["cardId"]
print("the single-use card" if paid == once.id else "the reusable card", p.receipt.status)
```
<!-- /example:rails-card-locks -->

It prints:

```text
the single-use card settled
```

The single-use card isn't locked to a merchant, so the log also has a warning. It goes to `stderr` unless you configure Python's logging. Its start is below, where the card's id and last four digits are the card's own:

```text
card ic_… (Stripe, ending 4242) isn't locked to a merchant: whoever gets its details can charge it anywhere, up to its limit. Stripe Issuing locks no card to a merchant: decline the others in your real-time authorizations.
```

A card's own details sent to a merchant's payment provider get the same warning. That covers ACP's `delegate_payment` and a UCP handler's tokenizer. Provo can't tell from a card's details whether the card is locked ([ACP](acp.md), [UCP](ucp.md)).

## From a config

`provo.setup()` makes your issuer's client from one config and attaches it ([The config: `provo.setup()`](../getting-started.md#the-config-provosetup)). `rails=rails` then pays with it. For cards alone:

<!-- config:card-stripe -->
```json
{
  "agent": {"name": "trip-agent", "receipt_signing_key": {"env": "PROVO_AGENT_SEED"}},
  "card": {"max_amount_per_payment": {"USD": "50"}},
  "stripe": {"secret_key": {"env": "STRIPE_TEST_KEY"}, "issuing": {}}
}
```

Line by line:

- **`card.max_amount_per_payment`** is the card rail's own cap per payment, per currency. A card whose limit is above it, or a card with no limit, is refused (`policy_blocked`) before it is handed over.
  - Here the cap is 50 USD. A card in any other currency can charge up to 100, Provo's default, since the cap names no `"default"`. Give a `"default"` to change that.
  - With no cap written, Provo's default applies: 100 in any currency, logged each time ([The config: `provo.setup()`](../getting-started.md#the-config-provosetup)).
  - `false` turns the cap off.
- **`stripe.issuing`** is Stripe Issuing on the card rail, through the agent's Stripe account (`stripe.secret_key`).
  - Empty, Provo only reads your cards. A key that reads Issuing will do.
  - `can_issue_cards: true` lets Provo issue and limit cards, with a key that writes. It needs `cardholder_id` (`ich_…`), the cardholder the cards are issued to.
  - `financial_account_id` (`fa_…`) is the financial account the cards spend from, if your account has one. It needs `can_issue_cards: true` too. Which accounts have one is Stripe's rule ([Stripe Issuing: what to know](#stripe-issuing-what-to-know)).
- **With Lithic,** write a `lithic` section instead of `stripe.issuing`: `{"api_key": {"env": "LITHIC_SANDBOX_KEY"}, "environment": "sandbox"}`. `environment` is `"sandbox"` or `"production"`.
  - The same switch, `can_issue_cards: true`, lets Provo issue and limit cards.
  - `account_token` is the account new cards go to, with `can_issue_cards: true` only.
- **With both issuers,** `rails=rails` pays each card at the issuer whose card ids it looks like.

<!-- example:rails-card-config -->
```python
import json
import os
from pathlib import Path

from stripe import StripeClient

from linkhash import provo

rails = provo.setup("provo.json", policy=provo.NO_POLICY)  # the card rail, through the agent's Stripe account
stripe = StripeClient(os.environ["STRIPE_TEST_KEY"])  # your agent's own, to issue its cards

saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []
key = f"trip-{len(receipts) + 1}"

issued = stripe.v1.issuing.cards.create(  # your agent's own step: a card for this purchase, limited to 0.01 USD
    params={
        "cardholder": os.environ["STRIPE_CARDHOLDER"],
        "currency": "usd",
        "type": "virtual",
        "status": "active",
        "spending_controls": {"spending_limits": [{"amount": 1, "interval": "all_time"}]},
    },
    options={"idempotency_key": f"card-{key}"},
)

def charge(card_id):  # the merchant charges the card (test mode: Stripe's test helpers do it)
    auth = stripe.v1.test_helpers.issuing.authorizations.create(params={"card": card_id, "amount": 1})
    return stripe.v1.test_helpers.issuing.authorizations.capture(auth.id)

p = provo.pay(
    "https://faredata.example/checkout",
    rails=rails,
    options=provo.card(issued.id, charge=charge, merchant="Fare Data Ltd"),
    idempotency_key=key,  # no agent_name: the config's
    prev_hash=receipts[-1]["receiptHash"] if receipts else None,
)
with saved.open("a") as f:
    f.write(json.dumps(p.receipt.to_dict()) + "\n")
shown = ("rail", "issuer", "cardId", "last4", "currency", "limitMinor", "authorizationId", "capturedMinor")
print(p.receipt.status, json.dumps({k: p.receipt.to_dict()["railDetail"][k] for k in shown}, indent=2))
```
<!-- /example:rails-card-config -->

The output is the receipt's status, then part of its `railDetail`. It prints:

```text
settled {
  "rail": "card",
  "issuer": "stripe",
  "cardId": "ic_1",
  "last4": "4242",
  "currency": "usd",
  "limitMinor": 1,
  "authorizationId": "iauth_1_ic_1",
  "capturedMinor": 1
}
```

The ids come from a local stand-in for Stripe. Stripe's own ids are longer.

## The building block: `payment()` and `paying_with`

`pay()` runs one `payment()` block ([The rails](README.md)). Open a block yourself when your agent's checkout is more than one step.

1. Inside the block, `cards.paying_with(card_id, merchant=…)` names the card, before the merchant sees it.
2. Your code pays at the merchant's checkout.
3. When the block ends, Provo reads the card's charges made during the block and writes `p.receipt`.

<!-- example:rails-card -->
```python
import json
import os
from pathlib import Path

from stripe import StripeClient

from linkhash.provo import NO_POLICY, LocalSigner, payment
from linkhash.provo.rails.card.stripe import attach

stripe = StripeClient(os.environ["STRIPE_TEST_KEY"])  # a test-mode key, with Issuing on
cards = attach(LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"])), stripe, policy=NO_POLICY)  # Provo only reads through it

saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []
key = f"trip-{len(receipts) + 1}"

# Your agent's own step: a card for this purchase, limited to 0.01 USD (Stripe's spending controls).
fa = os.environ.get("STRIPE_FINANCIAL_ACCOUNT")  # "fa_...", if the account's cards spend from one
card = stripe.v1.issuing.cards.create(
    params={
        "cardholder": os.environ["STRIPE_CARDHOLDER"],  # "ich_..."
        "currency": "usd",
        "type": "virtual",
        "status": "active",
        "spending_controls": {"spending_limits": [{"amount": 1, "interval": "all_time"}]},
        **({"financial_account_v2": fa} if fa else {}),
    },
    options={"idempotency_key": f"card-{key}"},  # a retry gets the same card
)

with payment(agent_name="trip-agent", idempotency_key=key, prev_hash=receipts[-1]["receiptHash"] if receipts else None) as p:
    cards.paying_with(card.id, merchant="Fare Data Ltd")  # before the merchant sees the card
    # The merchant charges the card (test mode: Stripe's test helpers do it).
    auth = stripe.v1.test_helpers.issuing.authorizations.create(params={"card": card.id, "amount": 1})
    stripe.v1.test_helpers.issuing.authorizations.capture(auth.id)

with saved.open("a") as f:
    f.write(json.dumps(p.receipt.to_dict()) + "\n")
print(p.receipt.to_dict()["railDetail"]["rail"], p.receipt.status)
```
<!-- /example:rails-card -->

`paying_with(card_id, *, merchant=None, merchant_id=None, url=None, keep_open=False)`:

- **`merchant`, `merchant_id`, `url`:** who you're paying, for the receipt's `intent.to`. They are its name, its id, and its checkout or site. A policy's `merchant_allowlist` matches them.
- **It returns the most the card can charge,** as a `Money` dict, or `None` for a card with no limit.
- **It raises** in these cases, and the card mustn't then be handed over:
  - outside a block;
  - for a card that isn't active;
  - for a second payment in the block (`OnePaymentPerBlock`);
  - for a card already paying in another open block;
  - for a policy's refusal (`PolicyBlocked`), or `ApprovalRequired` when your policy asks a person.
- **The most it can charge.** The card's smallest spending limit is the receipt's `intent.maxMoney`, and what your policies check. Set a limit for each purchase. A card with none can't be checked, so it is refused under a policy or a cap. On Stripe, a limit for some merchant categories only counts as none.
- **Reusing a card.** Pay later purchases with the same card, and each block's receipt counts only the charges made on it during that block. Keep one open block per card at a time. An issuer may limit how many cards you issue, and its limits per card then add up across the purchases on that card. Stripe's are in [Stripe Issuing: what to know](#stripe-issuing-what-to-know).
- **Retries.** Issue the card with an idempotency key of your own, as above, so a retried purchase gets the same card.
- **Never recorded:** the card number and CVC. At Lithic, the card that `paying_with` reads comes with both, and Provo drops them.

`attach()` also takes `max_amount_per_payment={currency: amount}`. It is the card rail's own cap per payment, like the config's cap above, with one difference: a currency it doesn't name is refused, unless it has a `"default"`. On a client you attach by hand, nothing is capped unless you give one.

### Letting Provo issue the card

If you'd rather Provo issued and limited cards for you, attach with a key that can write to your issuer:

- **At Stripe:** `attach(signer, stripe, policy=…, issuing=True, cardholder="ich_…", financial_account="fa_…")`. Give `financial_account` only if your account's cards spend from one. `cardholder` and `financial_account` work only with `issuing=True`, and raise `TypeError` without it.
- **At Lithic:** `attach(signer, lc, policy=…, issuing=True, account="…")`. `account` is the account new cards go to. Without one, they go to your program's default.

Then either of these calls replaces `paying_with` in the block:

- **`cards.issue(Money(…), merchant=…)`** issues a virtual card limited to this purchase, in all. It uses the block's idempotency key, so a retry gets the same card. It returns an `IssuedCard` with `id`, `last4`, `exp_month` and `exp_year`, plus `number` and `cvc` for your checkout. `reveal=False` leaves the number and CVC out.
- **`cards.use(card_id, Money(…))`** sets an existing card's limit to this purchase, per charge, and makes the card active. On a card attached read-only, it raises rather than write to it.

What to know about both:

- **The limit is the amount rounded down** to the currency's minor unit, such as cents for USD. It is never above the amount. Less than one minor unit is refused (`ValueError`), since a limit of 0 means no limit at all.
- **Neither locks the card to a merchant.** Lock it with your issuer's own controls before the agent hands it over ([Lock each card to its vendor](#lock-each-card-to-its-vendor)).
- **Provo never cancels a card on its own.** `cards.cancel(card_id)` cancels it when you call it, and returns whether the issuer took the cancellation.
- **Through `pay()`,** `provo.card(limit=Money(…), charge=…)` with no card issues one. With a card, it limits that card. Your `charge` step is then given the `IssuedCard`.

Here Provo issues a card for one purchase, limits it again for a second, then cancels it:

<!-- example:rails-card-issue -->
```python
import json
import os
from pathlib import Path

from stripe import StripeClient

from linkhash.provo import NO_POLICY, LocalSigner, Money, payment
from linkhash.provo.rails.card.stripe import attach

stripe = StripeClient(os.environ["STRIPE_TEST_KEY"])  # a test-mode key that writes to Issuing
cards = attach(
    LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"])),
    stripe,
    policy=NO_POLICY,
    issuing=True,
    cardholder=os.environ["STRIPE_CARDHOLDER"],  # "ich_...": Provo issues cards to this cardholder
)

saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []

def buy(pay_with):  # one purchase in its own block: pay_with names the card, then the merchant charges it
    with payment(
        agent_name="trip-agent",
        idempotency_key=f"trip-{len(receipts) + 1}",
        prev_hash=receipts[-1]["receiptHash"] if receipts else None,
    ) as p:
        card = pay_with()
        # Your checkout step hands card.number, card.cvc, card.exp_month and card.exp_year to the merchant.
        # Test mode: Stripe's test helpers play the merchant.
        auth = stripe.v1.test_helpers.issuing.authorizations.create(params={"card": card.id, "amount": 1})
        stripe.v1.test_helpers.issuing.authorizations.capture(auth.id)
    receipts.append(p.receipt.to_dict())
    with saved.open("a") as f:
        f.write(json.dumps(p.receipt.to_dict()) + "\n")
    return card, p.receipt.status

card, first = buy(lambda: cards.issue(Money("0.01", "USD"), merchant="Fare Data Ltd"))  # a new card, limited to it
_, second = buy(lambda: cards.use(card.id, Money("0.01", "USD"), merchant="Fare Data Ltd"))  # the same card again
print(first, second, "cancelled" if cards.cancel(card.id) else "still open")
```
<!-- /example:rails-card-issue -->

It prints:

```text
settled settled cancelled
```

## What the merchant did: outcomes

The receipt says what the merchant did with the card during the payment, at either issuer:

| What the merchant did | Receipt |
|---|---|
| Captured (Stripe) or cleared (Lithic) | `settled`, at the captured amount, which can be less than authorized. It is reversible, since refunds and disputes come later ([Refunds and disputes](#refunds-and-disputes)) |
| Authorized, not captured yet | `pending` (`pendingReason: counterparty`). `resolve()` records the capture |
| Declined | `failed` at stage `authorize`. The issuer's reason is in POV's terms, by each issuer's table below, and in `railDetail.declineReason` |
| Authorized, then released without a capture | `failed` at stage `settle` (`counterparty_rejected`). Nothing moved |
| Nothing: no charge on the card during the payment | `cancelled`. `keep_open=True` makes it `pending`, for a merchant who charges later |

POV is the Provo Outcome Vocabulary, the terms receipts use for outcomes ([How it works](../concepts.md)). A reason an issuer's table doesn't name is `counterparty_rejected`, POV's default. It means the issuer's or your program's own decision.

**Stripe Issuing's declines,** from the authorization's `request_history[].reason`:

| Stripe's reason | Receipt's code |
|---|---|
| `spending_controls`, `authorization_controls` (the card's limit, or the program's: [what to know](#stripe-issuing-what-to-know)) | `limit_exceeded` |
| `insufficient_funds` | `insufficient_funds` |
| `verification_failed` (a CVC or 3-D Secure check), `cardholder_verification_required`, `insecure_authorization_method`, `pin_blocked`, `account_disabled`, `cardholder_inactive`, `cardholder_blocked` | `credential_invalid` |
| `card_inactive`, `card_canceled`, `card_expired` | `credential_expired` |
| `network_fallback`, `stripe_internal_error` | `rail_unavailable` |
| `webhook_timeout` (your real-time authorization didn't answer in time) | `timeout` |
| the rest: `webhook_declined`, `suspected_fraud`, `not_allowed`, … | `counterparty_rejected` |

**Lithic's transactions:**

| Lithic transaction | Receipt |
|---|---|
| `PENDING` (authorized) | `pending`, until `resolve()` sees it cleared or released |
| `SETTLED` (cleared) | `settled` at its `settled_amount`, which can be less than authorized |
| `DECLINED` | `failed` at stage `authorize`, with Lithic's `result` in POV's terms. `USER_TRANSACTION_LIMIT`, the card's limit, is `limit_exceeded`. `INSUFFICIENT_FUNDS` is `insufficient_funds`. `CARD_CLOSED` and `CARD_PAUSED` are `credential_expired`. `UNAUTHORIZED_MERCHANT` and `MERCHANT_BLACKLIST` are `counterparty_rejected` |
| `VOIDED` or `EXPIRED` | `failed` at stage `settle`: released, never cleared |
| No transaction on the card during the payment | `cancelled`, or `pending` with `keep_open=True` |

When Lithic's result is its catch-all, `DECLINED`, the reason comes from the newest event's `detailed_results` ([Lithic: what to know](#lithic-what-to-know)). The receipt's `railDetail.declineReason` says which one. For example:

- `CARD_SPEND_LIMIT_EXCEEDED` is `limit_exceeded`, and so is `AUTH_RULE`, unless the rule is only on the merchant, category or country. That is POV's code for an amount or velocity cap, which a wait resets.
- A merchant, category or country rule is `counterparty_rejected`, POV's code for a merchant rule. Those are `AUTH_RULE_BLOCKED_MCC`, `PROGRAM_USAGE_RESTRICTION`, `MERCHANT_LOCKED_CARD_ATTEMPTED_ELSEWHERE`, and `AUTH_RULE` for a rule only on those.

**What `railDetail` records.** The example under [From a config](#from-a-config) prints part of it.

| Field | What it is |
|---|---|
| `rail`, `issuer` | `"card"`, and `"stripe"` or `"lithic"` |
| `cardId`, `last4`, `cardholder` | the card, its last four digits, and who holds it at the issuer (Stripe: the cardholder; Lithic: the card's account token) |
| `currency`, `limitMinor`, `categories` | the card's limit, in minor units of its currency, and its allowed merchant categories (Stripe) |
| `reused` | the card was limited again for this purchase (`cards.use`) |
| `authorizations`, `authorizationIds`, `authorizationId`, `authorizationStatus`, `approved` | how many charges the payment made, the ids of the approved ones, and the one the outcome rests on (a settled receipt's `railReference`) |
| `captureIds`, `capturedMinor` | what was captured, in minor units |
| `declineReason` | the issuer's reason for a decline |
| `merchantName`, `merchantCategory`, `merchantNetworkId` | the merchant, as the issuer saw it |

The card number and CVC are never in it.

`verify(…, checks=[CardChecks()])` also checks the card rail's own rules ([Checking receipts](../your-chain.md#checking-receipts)):

- a settled receipt points at its card's authorization;
- the card id is its issuer's;
- no charge is counted by two purchases.

## Quote and resolve

**A card has no price to quote.** A card can't ask a merchant its price, so `cards.quote()` is always `unsupported` (`unsupported_capability`). So is `provo.quote(url, rails=[cards], options=provo.card(…))`. That quote is still payable (`q.payable`). `provo.pay(q, rails=[cards], …)` pays with the card, and the card's limit is the most it can charge.

**`resolve()` settles a pending payment later,** once the merchant has captured it. Card payments often capture days after the authorization.

- `resolve(receipt, prev_hash=…, signer=…, stripe_client=…)` reads again from the issuer the charges the receipt recorded. At Lithic, pass `lithic_client=lc` instead.
- If the charges are final now, meaning captured, declined or released, it returns a new receipt that resolves the first, linked after `prev_hash`. Otherwise it returns `None`.
- It never pays again, and leaves the card as it is.
- With `provo.setup()`'s rails, `rails.resolve(receipt, prev_hash=…)` picks the issuer.

<!-- example:rails-card-resolve -->
```python
import json
import os
from pathlib import Path

from stripe import StripeClient

from linkhash.provo import NO_POLICY, LocalSigner, payment
from linkhash.provo.rails.card.stripe import attach, resolve

agent = LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"]))
stripe = StripeClient(os.environ["STRIPE_TEST_KEY"])  # a test-mode key, with Issuing on
cards = attach(agent, stripe, policy=NO_POLICY)

saved = Path("receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []
key = f"trip-{len(receipts) + 1}"

card = stripe.v1.issuing.cards.create(  # your agent's own step: a card for this purchase, limited to 0.01 USD
    params={
        "cardholder": os.environ["STRIPE_CARDHOLDER"],
        "currency": "usd",
        "type": "virtual",
        "status": "active",
        "spending_controls": {"spending_limits": [{"amount": 1, "interval": "all_time"}]},
    },
    options={"idempotency_key": f"card-{key}"},
)

with payment(agent_name="trip-agent", idempotency_key=key, prev_hash=receipts[-1]["receiptHash"] if receipts else None) as p:
    cards.paying_with(card.id, merchant="Fare Data Ltd")
    # The merchant authorizes the card, and captures later (test mode: Stripe's test helpers do it).
    auth = stripe.v1.test_helpers.issuing.authorizations.create(params={"card": card.id, "amount": 1})

stripe.v1.test_helpers.issuing.authorizations.capture(auth.id)  # later: the merchant captures
done = resolve(p.receipt, prev_hash=p.receipt.receipt_hash, signer=agent, stripe_client=stripe)
with saved.open("a") as f:
    for r in (p.receipt, done):
        if r is not None:
            f.write(json.dumps(r.to_dict()) + "\n")
print(p.receipt.status, "then", done.status if done else "still pending")
```
<!-- /example:rails-card-resolve -->

It prints:

```text
pending then settled
```

**Resolve a pending payment before the card pays again,** or give each purchase its own card.

- A receipt that recorded a charge is resolved from that charge alone.
- A payment still pending with no charge yet (`keep_open=True`) is resolved from every charge on the card since the payment began, added up. A later purchase's charge can't be told apart from its own.

## Refunds and disputes

**Refunds and disputes happen outside Provo.** A captured card payment is reversible. The merchant may refund some or all of it, or the cardholder may dispute it, which is called a chargeback. Neither goes through Provo:

- The merchant refunds through its own processor.
- You open a dispute with your issuer's SDK, such as Stripe's `issuing.disputes.create`. Opening it moves no money, and the card network decides it.

So Provo writes no receipt for either, and your chain records what was paid.

**To see what came back, look it up, read-only.** `money_back(receipt, receipts=…, stripe_client=…)` reads the settled receipt's charges. At Lithic, pass `lithic_client=lc` instead.

- It returns the refunds and disputes of every charge as `provo.MoneyBack` items. Each has a `kind`, the rail's `reference`, a `status`, an `amount`, and `final`, which says whether the money came back for good.
- A dispute that Stripe marks `expired`, or Lithic `CASE_CLOSED`, counts as lost.
- It raises for a receipt that isn't `settled`, that records no card or names only some of its charges (`linkhash-provo` 0.1.0 cut a long list), and when the issuer can't be read.
- `provo.check_refunds(receipts, stripe_client=…, …)` does the same for every rail at once ([Money that came back: refunds and disputes](../your-chain.md#money-that-came-back-refunds-and-disputes)).

Here, Stripe's test helper plays the merchant's refund:

<!-- example:rails-card-money-back -->
```python
import json
import os
from pathlib import Path

from stripe import StripeClient

from linkhash.provo.rails.card.stripe import money_back

stripe = StripeClient(os.environ["STRIPE_TEST_KEY"])
receipts = [json.loads(line) for line in Path("receipts.jsonl").read_text().splitlines()]
paid = next(r for r in reversed(receipts) if r["railDetail"]["rail"] == "card" and r["outcome"]["status"] == "settled")

# The merchant refunds the payment (test mode: Stripe's test helper does it).
capture = stripe.v1.issuing.authorizations.retrieve(paid["railReference"]).transactions[0]
stripe.v1.test_helpers.issuing.transactions.refund(capture.id, params={"refund_amount": 1})

found = money_back(paid, receipts=receipts, stripe_client=stripe)  # read-only: no receipt is written
print([(m.kind, m.amount["amount"], m.final) for m in found])
```
<!-- /example:rails-card-money-back -->

It prints `[('refund', '0.01', True)]`. Stripe lists a refund on its authorization. Lithic doesn't link a refund to its purchase, so `money_back` matches it from your chain ([Lithic: what to know](#lithic-what-to-know)).

## Stripe Issuing's own part

Stripe's adapter is `linkhash.provo.rails.card.stripe`. Every example above uses it. It has three calls:

- `attach(signer, stripe_client, *, policy, issuing=False, cardholder=None, financial_account=None, max_amount_per_payment=None)`
- `resolve(…, stripe_client=…)`
- `money_back(…, stripe_client=…)`

### Stripe Issuing: what to know

These are Stripe's rules, not Provo's, as stripe-python 17.0.0 and Stripe's test mode behave. [Stripe's Issuing docs](https://docs.stripe.com/issuing) are authoritative.

- **Cards spend from a financial account.** Newer Stripe accounts back Issuing with a Stripe financial account (`fa_…`) instead of an Issuing balance. On such an account, `balance.issuing` is empty. Pass the financial account when you issue cards. In Stripe's API it is `financial_account_v2`, as in the block example above. To `attach()`, it is `financial_account=`.
- **The financial account must be open.** While it is `pending`, Stripe refuses every card ("its status is pending"), and its funding address can't be added. In a sandbox it opens once Issuing's setup in the Dashboard is finished. Creating a first card there does it.
- **Funding it in test mode.** Credit the financial account's funding address with Stripe's test helper: `stripe.v2.money_management.test_helpers.financial_addresses.credit(address_id, {"amount": {"value": 500000, "currency": "usd"}, "network": "ach"})`. That is the stripe-python 17 call. The address is in `stripe.v2.money_management.financial_addresses.list(...)`, one per account. The money arrives a few seconds later.
- **Cardholders.** A cardholder needs a phone number before Stripe issues cards to it. A cardholder created seconds before its first charge may be declined with `cardholder_verification_required` while Stripe checks it. Create it ahead of time.
- **Program limits.** Stripe's standard Issuing program caps the whole account, in test mode too. It caps the cards made in a week, the spending in a week, and what each card spends in a day. Stripe's Dashboard and docs have your account's figures. These caps sit above any spending controls you set on a card or cardholder, so raising those doesn't help.
- **Over a program limit,** Stripe declines with `authorization_controls`, and the receipt is `failed`, `limit_exceeded`. Stripe's API reference calls that name deprecated, replaced by `spending_controls`, and stripe-python doesn't list it. Stripe's test mode still sends it for these limits.
- **Only Stripe support can raise program limits.** Reusing a card keeps you under the card count. But then the per-card daily limit covers all the purchases on that card.
- **No merchant lock on the card.** Stripe's spending controls name merchant categories and countries, never a merchant. To pay only one vendor, decline the others in your real-time authorizations ([Lock each card to its vendor](#lock-each-card-to-its-vendor)).
- **Single-use cards on Stripe's side.** Stripe can cancel a card after its first payment (`lifecycle_controls.cancel_after.payment_count: 1`). Provo doesn't set this, since whether a card lives on is your call. It does read it: of several cards, a single-use one goes before a reusable one.
- **Test charges you make by hand** with Stripe's test helpers stay held until captured. To release one, the `expire` test helper works. `reverse` fails for cards on a financial account.
- **Testing a decline.** The authorization test helper declines when its `verification_data` says the CVC didn't match (`{"cvc_check": "mismatch"}`). That is `verification_failed`, and a `failed` receipt with `credential_invalid`.
- **Testing an overcharge.** The test helper's `capture` takes a `capture_amount` above what was authorized, and captures it. The receipt is `settled` at what was captured. Above the card's own limit, it has the `anomalies` `settled_above_ceiling` and `settled_above_offer`, which `verify` recomputes.
- **No mandate goes to the card network.** Issuing has no field that carries an AP2 mandate with a card payment, so no network checks one ([What to check, and what Provo can't](../mandates.md#what-to-check-and-what-provo-cant)). On cards, your limits are a policy ([Your own limits](../limits.md)).

### Testing against Stripe

- **With no money:** use a test-mode key with Issuing enabled. Stripe's test helpers play the merchant, and no money moves.
- **The program's limits count in test mode,** as above. Reuse one cardholder and card across runs instead of issuing new ones each time. Keep test charges small, since a card's daily limit covers every charge on it.
- **Provo's own tests** run offline against a stand-in for Stripe's Issuing API, as this page's examples do, and also against test mode. See [Tests](../contributing.md#tests), and the key in [Setting up testnets and keys](../testnets.md).

## Lithic's own part

Lithic's adapter is `linkhash.provo.rails.card.lithic`. It has three calls:

- `attach(signer, lithic_client, *, policy, issuing=False, account=None, max_amount_per_payment=None)`
- `resolve(…, lithic_client=lc)`
- `money_back(…, lithic_client=lc)`

With `issuing=True`, `cards.issue` makes a `VIRTUAL` card limited to the purchase for good (`spend_limit_duration: FOREVER`). `cards.use` sets a card's limit per transaction (`TRANSACTION`). `cards.cancel` closes a card for good.

Here is a payment block with a Lithic card the agent issued itself. In Lithic's sandbox, its simulations play the merchant:

<!-- example:rails-lithic -->
```python
import json
import os
from pathlib import Path

import lithic

from linkhash.provo import NO_POLICY, LocalSigner, payment
from linkhash.provo.rails.card.lithic import attach

lc = lithic.Lithic(api_key=os.environ["LITHIC_SANDBOX_KEY"], environment="sandbox")
cards = attach(LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"])), lc, policy=NO_POLICY)  # Provo only reads
card = lc.cards.retrieve(os.environ["LITHIC_CARD"])  # a card your agent issued, with a spend limit

saved = Path("receipts.jsonl")  # the same chain as the other rails
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []

with payment(
    agent_name="trip-agent",
    idempotency_key=f"trip-{len(receipts) + 1}",
    prev_hash=receipts[-1]["receiptHash"] if receipts else None,
) as p:
    cards.paying_with(card.token, merchant="Example Hotel")
    # the merchant's side, played by the sandbox: authorize 9.50, then clear it
    t = lc.transactions.simulate_authorization(amount=950, descriptor="Example Hotel", pan=card.pan, mcc="7011")
    lc.transactions.simulate_clearing(token=t.token)

with saved.open("a") as f:
    f.write(json.dumps(p.receipt.to_dict()) + "\n")
print(p.receipt.to_dict()["railDetail"]["issuer"], p.receipt.status)
```
<!-- /example:rails-lithic -->

### Lithic: what to know

These are Lithic's rules, not Provo's, as lithic-python 0.135.0 and Lithic's sandbox behave. [Lithic's docs](https://docs.lithic.com) are authoritative.

- **Card limits.** A card's `spend_limit` is in USD cents, over a `spend_limit_duration`: `TRANSACTION`, `MONTHLY`, `ANNUALLY` or `FOREVER`. It is the most one purchase can charge, so it is the receipt's `intent.maxMoney`. `0` means the card has no limit of its own, and Provo refuses such a card under a policy or a cap.
- **No categories on the card.** Lithic cards take no merchant categories, since Lithic does that with auth rules. So `issue` and `use` refuse `categories`, and limits in a currency other than USD (`ValueError`).
- **Card states.** A card is `OPEN`, `PAUSED` or `CLOSED`, and `CLOSED` is for good. A physical card may also be `PENDING_FULFILLMENT` or `PENDING_ACTIVATION`. Provo pays only with an `OPEN` card, and `cards.use()` opens a `PAUSED` one again. To stop a card for good, close it.
- **Auth rules are drafts until promoted.** `auth_rules.v2.create` makes a rule's draft. A draft only shadows, which means it declines nothing. `auth_rules.v2.promote` makes it the rule's current version ([Authorization Rule Lifecycle](https://docs.lithic.com/docs/auth-rule-lifecycle)).
- **Which rules Provo reads.** Provo reads a card's locks from the rules bound to the card itself (`auth_rules.v2.list(card_token=…)`), and only those that are active with a current version. A rule on the card's account or program isn't read. A key that can't read auth rules still pays. The card is then taken as locked to no merchant, with a warning in the log.
- **The sandbox declines nothing for a `MERCHANT_LOCK` rule.** That holds for one you make, and for the one Lithic writes on a `MERCHANT_LOCKED` card at its first charge. Lithic's own rule results (`auth_rules.v2.list_results`) show such a rule evaluated in force, with no action. So in the sandbox, a `MERCHANT_LOCKED` card pays anywhere after its first charge.
- **Lock with a conditional rule instead.** Lithic's [Authorization Rules](https://docs.lithic.com/docs/authorization-rules-v2) guide lists the rule types you make: conditional, velocity limit, and custom code. It says `MERCHANT_LOCK` rules are often Lithic-managed. A conditional rule that declines every merchant but yours is enforced in the sandbox ([Lock each card to its vendor](#lock-each-card-to-its-vendor)).
- **A rule's decline says little.** A conditional rule's decline is `DECLINED` with the detailed result `AUTH_RULE`, whatever the rule checks, a merchant or an amount. The event's `rule_results` names the rule that declined, and Provo reads that rule.
  - A rule only on where the card pays, meaning its merchant, category or country, is `counterparty_rejected`.
  - Any other rule is `limit_exceeded`. So is a rule Provo can't read, with a warning in the log.
  - In the sandbox, a velocity limit's decline comes as `USER_TRANSACTION_LIMIT` (`CARD_SPEND_LIMIT_EXCEEDED`). A conditional rule on a merchant category declines as `PROGRAM_USAGE_RESTRICTION`.
- **Why a charge was declined.** A transaction's `result` can be coarse. `DECLINED` is Lithic's catch-all, for a reason not among its other results. The specific reason is in each event's `detailed_results` list, as Lithic's API reference describes. Provo reads the result first, then the newest event's detailed results. The receipt's `railDetail.declineReason` names the most specific one.
- **Sandbox declines by merchant.** In the sandbox, a merchant category your program restricts, such as gambling (`7995`), is declined as `DECLINED` with the detailed result `PROGRAM_USAGE_RESTRICTION`. A merchant it blocks is declined as `MERCHANT_BLACKLIST` with the same detailed result. Both are `counterparty_rejected`.
- **New transactions are listed about a second later.** A transaction just made can be "not found" for about a second. A simulation acting on it then, such as `simulate_clearing`, answers 404 "Transaction was not found", so ask again.
- **Provo waits for that too.** When a payment finds no charge on the card, Provo asks again every half second, for up to three seconds, before it calls the payment `cancelled`. So a payment where nobody charges takes three seconds longer to end.
- **A clearing, and a void, show later.** A clearing can take a moment to show, so a receipt read just after it can still be `pending`. `resolve()` settles it. In the sandbox, a void can take from 20 seconds to a few minutes to show.
- **A refund isn't linked to its purchase.** Lithic records a merchant's refund as a transaction of its own, a `RETURN`, which is a credit. So `money_back()` counts a refund for a purchase when all of these hold:
  - it is on the same card, from the same merchant, by its descriptor;
  - it comes after that purchase, and before the card's next settled purchase at that merchant, as the receipts you pass show.

  Refunds are counted oldest first, and never for more than the purchase settled.
- **Simulated merchants.** A merchant descriptor must be 1 to 25 characters, and `simulate_authorization` refuses longer ones. The simulated merchant's category is a 4-digit MCC, such as `3000` for airlines or `7011` for hotels. Its ID is `merchant_acceptor_id` ([Simulating Card Transactions](https://docs.lithic.com/docs/simulating-transactions)).
- **Testing a decline.** The sandbox declines a merchant category it doesn't allow, such as gambling (`7995`). That is `DECLINED`, and a `failed` receipt with `counterparty_rejected`. It also declines a merchant in a sanctioned country (`merchant_acceptor_country` `IRN`) as `MERCHANT_BLACKLIST`, also `counterparty_rejected`. A `pin` isn't checked on a card that has none, so the charge is approved.
- **Testing an overcharge.** `simulate_clearing` takes an `amount` above what was authorized, and clears it. The receipt is `settled` at that amount. Above the card's own limit, it has the `anomalies` `settled_above_ceiling` and `settled_above_offer`.
- **The key and the client.** A sandbox key comes from the sandbox dashboard. Always make the client with `environment="sandbox"` when testing, since the same SDK talks to production otherwise.
- **No mandate goes to the card network** here either. Lithic's API has no field that carries an AP2 mandate ([What to check, and what Provo can't](../mandates.md#what-to-check-and-what-provo-cant)).

### Testing against Lithic

- **With no money:** use a sandbox key, and a client made with `environment="sandbox"`. Lithic's simulations play the merchant: an authorization, a clearing for the same or another amount, a void, a return. The sandbox caps no number of cards.
- **Provo's own tests** run offline against a stand-in for Lithic's API, as this page's Lithic examples do, and also against the sandbox. See [Tests](../contributing.md#tests), and the key in [Setting up testnets and keys](../testnets.md).
