# AP2 mandates: the user's limits, on UCP checkouts

An **AP2 mandate** is the user's signed permission for an agent to spend. It says up to how much per payment and in total, how often, to whom, with what, and until when. AP2 is the Agent Payments Protocol.

- **It comes in where the protocol carries it: a UCP checkout under UCP's AP2 extension.** The business signs each checkout and asks for the user's mandates at `complete`. `ucp.mandates()` checks the checkout against them and closes them for that one checkout.

  The business then checks the checkout mandate, and your credential provider and the business's payment processor check the payment mandate ([A UCP checkout under the user's mandates](#a-ucp-checkout-under-the-users-mandates)).
- **Your policy decides first, and a mandate never decides alone.** Your policy is the umbrella over the mandate. [Your policy, and the user's mandate](limits.md#your-policy-and-the-users-mandate) has the rule, with a worked table.
- **Anywhere else, a mandate doesn't apply,** and your policy decides alone ([Everywhere else, your policy decides](#everywhere-else-your-policy-decides)).
- **In its own currency, and never a token.** AP2 counts ISO 4217 currencies such as `USD` and `EUR`, and a mandate counts checkouts in its own. A checkout in another currency is refused, never converted.

  A token such as `USDC` or `ETH` isn't a currency AP2 counts. `mandate()` refuses a mandate in one with `ValueError` when it's made, since your policy decides crypto ([Your policy, and the user's mandate](limits.md#your-policy-and-the-users-mandate)).

**Open and closed mandates.**

- The user's bank or agent provider signs an *open* mandate. It holds the limits, and the agent's AP2 key holds it.
- For each checkout, the agent writes a *closed* mandate from it, signed with that key: this payment, this amount, this payee. The closed one is what the business checks, and what a receipt carries.
- One open mandate covers many payments, until its total, its number of uses or its time runs out. Provo counts what's already spent from the receipts you pass in `receipts=`.

Provo uses the official AP2 SDK, [google-agentic-commerce/AP2](https://github.com/google-agentic-commerce/AP2), at the commit [Install](#install) pins. Its package calls itself version 0.1. Provo uses it for the mandates' signatures and its own checks, and adds what AP2 leaves to the caller: the checkout's total, and what was already spent.

## Install

The AP2 SDK isn't on PyPI. Install it from GitHub, pinned to the commit Provo is tested against:

```bash
pip install "ap2 @ git+https://github.com/google-agentic-commerce/AP2@e1ea56db72a6385bce3e5c1112b3a56ce60acb43"
```

- **Not `pip install ap2`.** That installs someone else's package with the same name. Without AP2's SDK, `mandate()` raises `ImportError` with the line above.
- **Newer dependencies.** AP2's own package metadata pins older pydantic, cryptography and pytest versions. Provo is tested with newer ones, listed in `packages/linkhash-provo/pyproject.toml` under `[tool.uv] override-dependencies`. If pip refuses the pins, install those newer versions alongside it.

## How it works

```text
limits = provo.policy(policy_id="trip", max_per_tx={"USD": "500"})                      # yours: it decides first
rails = provo.setup("provo.json", policy=limits)                                          # given once, where the rails are set up
m = mandate(open_mandate, issuer_key=…, agent_key=…, receipts=saved, checkout_mandate=…)  # the user's, made once
p = provo.pay(url, rails=rails, options=provo.ucp(cart=…, credential=step, credential_provider=…), mandates=m,
              idempotency_key=…, prev_hash=…)  # step(checkout, payment_mandate): asks your credential provider
```

- **The open mandates.** The user's bank or agent provider signs them, with the agent's AP2 key as their holder (`cnf`). There are two: a payment mandate, which says how much, and a checkout mandate, which says which shops and which items.
- **What `mandate()` refuses.** It raises `ValueError` for a mandate that doesn't verify against `issuer_key`, has expired or isn't valid yet, is bound to another key, or counts in a currency that isn't ISO 4217's, such as a token. AP2's own `verify` doesn't check expiry, so Provo does.
- **On a UCP checkout under UCP's AP2 extension.** Use `pay(..., mandates=m)`, or `with m:` around a `payment()` block. Either way, go through rails set up or a client attached with your policy (`policy=limits`).
- **The order of checks.** `ucp.mandates(shop, checkout, credential_provider=…)` checks, in order:
  1. the business's signature, when you gave its keys,
  2. the checkout's total, by your policy,
  3. the payment against the user's payment mandate. One that names its checkout mandate (AP2's `payment.reference`) pays only under that one, so give `mandate()` that `checkout_mandate=`,
  4. the checkout against the open checkout mandate.

  It then hands you both closed mandates, before the payment token is asked for. As AP2 orders it, your credential provider gets the payment mandate, checks it, and issues the payment token that carries it ([A UCP checkout under the user's mandates](#a-ucp-checkout-under-the-users-mandates)).
- **If it doesn't fit, nothing is sent,** and no payment token is asked for. The receipt is `policy_blocked`, its verdict gives AP2's reason, and the block raises `provo.MandateViolation`, a kind of `PolicyBlocked`.
- **After each payment, what it charged.** A settled payment counts at its `amountSettled`. A `settlement_unknown` or `pending` one counts at its `intent.maxMoney`, since money may have moved, until `resolve()` records the real amount. A charge above what was authorized is flagged on the receipt as `settled_above_ceiling` and listed in `m.violations`.
- **Several mandates, one per currency.** Use `mandates=[usd, eur]`, or nested `with` blocks. Each checkout is decided by the mandate that counts its currency. Two that count the same currency raise `ValueError` when you call, before anything is sent.
- **The receipts.** `intent.mandateRef` is `ap2:<open mandate>:<closed mandate>`. The first part is the open mandate's digest, `m.id`. The second is AP2's own receipt reference, the SHA-256 of the closed mandate's JWT. `p.mandate` is the whole presentation: the open payment mandate and the closed one.
- **Made once, then passed or opened.** `mandate()` makes the mandate. Pass it to `pay()` or `quote()` as `mandates=`, or open it as a block with `with m:`. Unlike your policy, which is given once where the rails are set up or attached ([Your own limits](limits.md#how-it-works)), a mandate goes with each payment.
- **Checkouts at once can't overspend it.** Like a policy, one mandate object holds what each checkout it decides may charge. That holds whether it's given to each checkout or open in each thread. It reads `receipts=` once, when it's made.

## The bank's side

In production the user's bank or agent provider issues the mandates, not your code. This stand-in gives the page's examples something to run against ([A UCP checkout under the user's mandates](#a-ucp-checkout-under-the-users-mandates) and [Everywhere else, your policy decides](#everywhere-else-your-policy-decides)):

<!-- example:ap2-issue -->
```python
# A stand-in for the user's bank: in production it issues the mandate, not your code.
import json
import time

from ap2.sdk.generated.open_checkout_mandate import AllowedMerchants, OpenCheckoutMandate
from ap2.sdk.generated.open_payment_mandate import AgentRecurrence, AmountRange, Budget, OpenPaymentMandate
from ap2.sdk.generated.types.merchant import Merchant
from ap2.sdk.mandate import MandateClient
from cryptography.hazmat.primitives.asymmetric import ec
from jwcrypto.jwk import JWK

def new_key(kid):
    key = json.loads(JWK.from_pyca(ec.generate_private_key(ec.SECP256R1())).export())
    return JWK(**{**key, "kid": kid})

bank, agent = new_key("bank"), new_key("agent")  # the agent's AP2 key; not its receipt key
now = int(time.time())
open_mandate = MandateClient().create(
    payloads=[
        OpenPaymentMandate(
            constraints=[
                AmountRange(currency="USD", max=5),  # at most 0.05 USD per payment (in cents)
                Budget(currency="USD", max=0.02),  # at most 0.02 USD in all
                # for payments the agent makes again and again, whenever it needs to (built with model_construct:
                # an AP2 SDK quirk, in the Reference)
                AgentRecurrence.model_construct(type="payment.agent_recurrence", frequency="ON_DEMAND"),
            ],
            cnf={"jwk": json.loads(agent.export_public())},  # held by the agent's key
            iat=now,
            exp=now + 3600,
        )
    ],
    issuer_key=bank,
)
# For the checkouts that ask for one per purchase (UCP's AP2 extension, below): which shops.
checkout_mandate = MandateClient().create(
    payloads=[
        OpenCheckoutMandate(
            constraints=[AllowedMerchants(allowed=[Merchant(id="fare-shop", name="Fare Shop")])],
            cnf={"jwk": json.loads(agent.export_public())},
            iat=now,
            exp=now + 3600,
        )
    ],
    issuer_key=bank,
)
with open("mandate.txt", "w") as f:
    f.write(open_mandate)
with open("checkout-mandate.txt", "w") as f:
    f.write(checkout_mandate)
with open("bank.pub.jwk", "w") as f:
    f.write(bank.export_public())
with open("agent.jwk", "w") as f:
    f.write(agent.export_private())
```
<!-- /example:ap2-issue -->

**A budget is for repeated payments.** AP2 counts `payment.budget` across the payments that `payment.agent_recurrence` allows. Here that is `ON_DEMAND`, whenever the agent needs to; `max_occurrences` caps how many. AP2's SDK refuses recurrence without an amount range and a budget beside it.

**An amount range alone limits each payment, not how many or the total.** Three checkouts of 300 USD all pass a mandate whose only limit is 500 USD a payment. To cap the total, add a budget. To cap the count, add recurrence with `max_occurrences`, and the budget AP2's SDK asks for beside it: `max_occurrences=1` is a mandate for one purchase.

## A UCP checkout under the user's mandates

A UCP business that uses the AP2 mandates extension signs each checkout. At `complete` it asks for two mandates:

- a **checkout mandate**, "the user approved this checkout", which embeds the business's signed checkout,
- a **payment mandate**, "and pays this much for it".

Both are bound to the signed checkout's hash, so neither can be used for another checkout.

`ucp.mandates(shop, checkout, credential_provider=…)`, inside the `payment()` block, does this in order:

1. It checks the business's signature, when you gave its keys.
2. Your policy decides the checkout's total.
3. It checks the payment against the user's payment mandate, the budget.
4. It checks the checkout against the user's open checkout mandate: which shops, which items.
5. Only then does it hand you both closed mandates.

If anything says no, nothing is sent, and no payment token is asked for:

- **The business's signature doesn't hold:** the block raises `ucp.MerchantAuthorizationInvalid`, and the receipt is `failed`.
- **Your policy or the mandate refuses:** the block raises `PolicyBlocked`, or `MandateViolation` when it's the mandate, and the receipt is `policy_blocked`.
- **The closed payment mandate is signed before it's checked.** So when the mandate refuses, `ucp.mandates()` returns none, but the refused receipt can carry it, in `intent.mandate`.

Then comes AP2's own order, from its flows for an agent that pays on its own under open mandates:

1. **The payment mandate goes to the user's credential provider,** to whom it's addressed (`credential_provider=`, its `aud`). The provider checks it before it issues the payment token, and the token carries the mandate.
2. **`complete` carries that token** as the instrument's `credential` (UCP's `credential.token`), along with the checkout mandate (`ap2.checkout_mandate`).
3. **The business checks the checkout mandate, and its payment processor checks the payment mandate** inside the token.

The user's open checkout mandate comes from their bank or agent provider, like the budget: `checkout-mandate.txt`, from [The bank's side](#the-banks-side). Attach the shop's client with your policy, and open the `mandate()` block with both mandates around the payment. Run against a fresh mandate from [The bank's side](#the-banks-side), it settles:

<!-- example:ap2-ucp -->
```python
import json
import os
from pathlib import Path

import httpx
from jwcrypto.jwk import JWK

from linkhash.provo import LocalSigner, PolicyBlocked, payment, policy
from linkhash.provo.mandates.ap2 import mandate
from linkhash.provo.rails import ucp

signer = LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"]))
keys = httpx.get("https://shop.example/.well-known/ucp").json()["keys"]  # the business's signing keys, from its profile
platform = {"UCP-Agent": 'profile="https://agent.example/ap2/.well-known/ucp"'}  # your UCP profile, which lists AP2
limits = policy(policy_id="trip", max_per_tx={"USD": "1"})  # your own limits: they decide first
shop = ucp.attach(
    signer, httpx.Client(base_url="https://shop.example/ucp", headers=platform), policy=limits, business_keys=keys
)
PROVIDER = "https://cp.example"  # the user's credential provider: whom the payment mandate is for

saved = Path("ucp-receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []

with (
    mandate(
        Path("mandate.txt").read_text(),
        issuer_key=JWK.from_json(Path("bank.pub.jwk").read_text()),
        agent_key=JWK.from_json(Path("agent.jwk").read_text()),
        receipts=receipts,
        checkout_mandate=Path("checkout-mandate.txt").read_text(),  # which shops the user allows
    ),
    payment(
        agent_name="trip-agent",
        idempotency_key=f"trip-ucp-{len(receipts) + 1}",
        prev_hash=receipts[-1]["receiptHash"] if receipts else None,
    ) as p,
):
    checkout = shop.post("/checkout-sessions", json={"line_items": [{"item": {"id": "fares"}, "quantity": 1}]}).json()
    try:
        # the business's signature, your policy, the user's mandates; then both closed, the payment mandate for PROVIDER
        signed = ucp.mandates(shop, checkout, credential_provider=PROVIDER)
        # AP2: your credential provider checks the payment mandate, then issues the payment token that carries it
        asked = {"checkout_id": checkout["id"], "payment_mandate": signed["payment_mandate"]}
        token = httpx.post("https://cp.example/token", json=asked)  # its own API: each provider has one
        token.raise_for_status()
        instrument = {"id": "card-1", "handler_id": "wallet", "type": "card", "credential": token.json()}
        shop.post(
            f"/checkout-sessions/{checkout['id']}/complete",
            json={"payment": {"instruments": [instrument]}, "ap2": {"checkout_mandate": signed["checkout_mandate"]}},
        )
    except PolicyBlocked as e:  # your policy, or the user's mandate (MandateViolation), said no
        print("refused, nothing sent:", e)

with saved.open("a") as f:
    f.write(json.dumps(p.receipt.to_dict()) + "\n")
detail = p.receipt.to_dict()["railDetail"]
print(p.receipt.status, detail["merchantAuthorizationVerified"], detail["checkoutMandateRef"] is not None)
```
<!-- /example:ap2-ucp -->

It prints:

```text
settled True True
```

- **Where the payment mandate goes.** It goes to your credential provider, and on in the payment token the provider issues. In UCP that is `credential.token`, a "composite token". The token's format belongs to the provider and its payment handler, and neither UCP nor AP2 defines it. Provo sends the credential your provider returns as it is.
- **Through `pay()`.** Use `provo.ucp(cart=…, credential=step, credential_provider=PROVIDER)`. Your step is called as `step(checkout, payment_mandate)`, and what it returns is the credential.
- **Credentials that can't carry the mandate are refused.** Under the extension these raise `TypeError` before anything is decided:
  - a step that takes the checkout alone,
  - UCP's tokenizer, `ucp.tokenize`, since UCP's tokenize request has no field for a mandate,
  - the config's `stripe.shared_payment_tokens`, since Stripe doesn't take AP2 mandates.

  A missing `credential_provider` raises `ValueError`.
- **A token asked for too early isn't asked for at all.** For a signed checkout, a token request before `ucp.mandates()` has closed the mandates raises `ucp.MandateRequired`. The provider must see the payment mandate first.
- **The receipt.** `railDetail` carries `checkoutHash`, the signed checkout's hash, then `merchantAuthorizationKid` and `merchantAuthorizationVerified`, and `checkoutMandateRef`, the hash of the closed checkout mandate sent. `intent.mandateRef` names the payment mandate. Its `verdict` lists your policy's decision first, then the mandate's.
- **Asking the user.** Provo writes the mandates from what it's given. The user may approve each checkout first: in AP2's "human present" flow, the bank issues a checkout mandate for that one checkout. Or the user may approve once, for some shops, as here. That is your app's choice.
- **Quoting first.** `provo.quote(url, rails=[shop], options=provo.ucp(cart=…), mandates=m)` checks the signed checkout as `pay()` would: the signature, then your policy, the payment mandate and the open checkout mandate. A signature that doesn't hold makes the quote `unsupported`. It opens the checkout to price it.

  It hands out no closed mandate, asks for no token, holds nothing and completes nothing. So a checkout they refuse shows its `deny` on the quote, before the user is asked to confirm it. A quote needs no credential provider, since its closed mandate is never sent.

**Your credential provider, in production.** Provo's part ends when it hands the payment mandate to your step. What the provider then does decides whether a token can leak, be replayed, or pay too much. A real one does these:

| | In production | Why |
|---|---|---|
| Who runs it | a party the user trusts (their bank, wallet or card issuer), on its own infrastructure | AP2: the provider is the source of the payment credentials for the purchase |
| Its keys | only the provider holds the user's payment credentials, in a KMS or a secret manager; the agent holds none | AP2 treats agents as potential attackers; see [Your keys, and where they should live](production.md#your-keys-and-where-they-should-live) |
| The issuer's key | the issuer's published keys, which the provider trusts itself, never keys the agent or the business passes it | AP2: the provider must verify the user's signature on the payment mandate |
| What it checks, before it issues anything | in deterministic code, with AP2's SDK: the chain under the issuer's key, that it's addressed to the provider (`aud`), its expiry, its binding to the checkout (`transaction_id`: the signed checkout's hash), and the open mandate's constraints, counted against its own record; on its own: the checkout's total and currency are the mandate's, and one token per checkout | AP2: verify the chain, closed values against the open ones, and every constraint (an unknown one fails), and release the credential only then. AP2 leaves replay to the provider (it may refuse overlapping mandates): refuse it |
| What it issues | a token for that checkout only: for its total, to the business, for a short time (a Stripe shared payment token to the business's Stripe profile, say) | AP2: the provider scopes the payment credential |
| A refusal | AP2's own answer: a payment receipt with the error | AP2 |
| How the agent reaches it | TLS, with the agent authenticated (signed requests, as UCP's are, or mutual TLS) | AP2 names no transport: each payment mandate's key binding ties it to the agent's key, not the connection |
| Its record | a durable store, kept as long as disputes can come | a budget's check needs the payments made under it, and a dispute needs the mandate |

## Everywhere else, your policy decides

On every other payment the mandate doesn't come in:

- ACP, cards, and UCP checkouts the business doesn't sign carry no mandate.
- x402 and MPP pay in tokens, which AP2 doesn't count ([Crypto is the policy's alone](limits.md#how-it-works)).

You can still pass the user's mandate to every call. Your policy decides those payments alone, and their receipts carry no mandate. Through a client attached with no policy (`NO_POLICY`), a payment under a mandate is refused before anything is signed, since a mandate never decides alone.

Here, with the bank's mandate from [The bank's side](#the-banks-side), the agent pays a UCP checkout that the business doesn't sign, because your platform's profile doesn't list AP2. It pays with a card through the business's tokenizer:

<!-- example:ap2-elsewhere -->
```python
import os
from pathlib import Path

import httpx
from jwcrypto.jwk import JWK

from linkhash import provo
from linkhash.provo import LocalSigner, PolicyBlocked
from linkhash.provo.mandates.ap2 import mandate
from linkhash.provo.rails import ucp

signer = LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"]))
platform = {"UCP-Agent": 'profile="https://agent.example/.well-known/ucp"'}  # your UCP profile, without AP2
limits = provo.policy(policy_id="trip", max_per_tx={"USD": "1"})


def clients(policy):  # the business's client and its handler's tokenizer, attached with the policy that decides
    shop = ucp.attach(signer, httpx.Client(headers=platform), policy=policy)
    tokenizer = ucp.attach(signer, httpx.Client(base_url="https://tokenizer.example/ucp"), policy=policy)
    return shop, tokenizer


usd = mandate(
    Path("mandate.txt").read_text(),  # the bank's, in USD (the bank's side, above)
    issuer_key=JWK.from_json(Path("bank.pub.jwk").read_text()),
    agent_key=JWK.from_json(Path("agent.jwk").read_text()),
)
instrument = {"id": "card-1", "handler_id": "stripe_payments", "type": "card", "selected": True}
cart = {"line_items": [{"item": {"id": "fares"}, "quantity": 1}], "payment": {"instruments": [instrument]}}
card = {"type": "pan", "number": "4242424242424242", "expiry_month": 12, "expiry_year": 2030}

shop, tokenizer = clients(limits)  # under your policy
fares = provo.ucp(cart=cart, credential=ucp.tokenize(tokenizer, credential=card))
p = provo.pay(
    "https://shop.example/ucp", rails=[shop], options=fares, mandates=usd,
    agent_name="trip-agent", idempotency_key="trip-1", prev_hash=None,
)
print(p.receipt.status, p.receipt.to_dict()["intent"]["mandateRef"])  # your policy decided it, alone
shop, tokenizer = clients(provo.NO_POLICY)  # with no policy, said outright: the mandate is alone
fares = provo.ucp(cart=cart, credential=ucp.tokenize(tokenizer, credential=card))
try:
    provo.pay(
        "https://shop.example/ucp", rails=[shop], options=fares, mandates=usd,
        agent_name="trip-agent", idempotency_key="trip-2", prev_hash=p.receipt.receipt_hash,
    )
except PolicyBlocked as e:  # refused before anything was signed: its receipt is e.payment's
    print(e.payment.receipt.status, "-", e)
```
<!-- /example:ap2-elsewhere -->

It prints:

```text
settled None
policy_blocked - a mandate never decides a payment alone: give a policy() too, which decides every payment (the user's mandate also decides a UCP checkout under UCP's AP2 extension, after the policy)
```

- **Why only there.** Provo follows each protocol. UCP's AP2 extension is the one that carries the user's mandates to the merchant. ACP's delegated token carries an allowance of its own instead, which its payment provider enforces: the most it can charge, one checkout, one merchant and an expiry. x402, MPP and the card issuers carry none.
- **Crypto is your policy's, per token** ([How it works](limits.md#how-it-works)). A USDC limit counts USDC, and nothing converts it to the mandate's currency. The same holds on x402 or MPP, mandate given or not.

## Where the mandate goes

A receipt that the user's mandate decided names it in `intent.mandateRef`, as `ap2:<open mandate>:<closed mandate>`, each part the hash AP2 gives it.

The presentation itself is the user's open mandate and this payment's closed one. It goes where the personal values' implementation says: `setup(personal=…)`, the same object that writes a payment's purpose ([The purpose, hashed](concepts.md#the-purpose-hashed)).

`mandateRef` is computed the same either way, so where the presentation went doesn't change what binds the receipt to it.

- **Inside the receipt, by default** (`PlainPersonal`). `intent.mandate` carries the presentation, so the receipts check themselves. But a mandate may hold personal data: whom the user pays, what for, and the issuer's own fields. Inside the receipt's hash it stays for good, for everyone you show the receipt to.

  So the first time a process writes one, it logs a warning saying so. You choose; Provo doesn't forbid it.
- **Beside the receipt.** Use `provo.setup(config, policy=…, personal=provo.SaltedPersonal())`, or `payment(..., personal=provo.SaltedPersonal())` for a block of your own, or your own implementation.
  - `intent.mandate` is `null`, and `mandateRef` stays inside.
  - The presentation comes back on `p.receipt.beside["mandate"]`, outside the receipt and its hash.
  - Keep it with the receipt to check the receipt against its mandate later. A store with `beside(receipt_id, values)` is given it once the receipt is kept, with `apay(store=…)`.
  - Erase it when you must. The receipt still verifies, and its mandate checks then say they weren't run.
- **Your own.** `kept("mandate", presentation, signer, idempotency_key=…)` returns `({"mandate": presentation or None}, presentation or None)`. That is the receipt's `intent.mandate`, and what to keep beside it ([`linkhash.provo.spec.personal`](../packages/linkhash-provo/src/linkhash/provo/spec/personal.py)).

## What to check, and what Provo can't

Provo can't control how an agent calls it. These are the recommended calls, and what each protects against.

- **Pass every receipt you keep under the mandate** each time you open `mandate()`, as you pass `prev_hash`. A missing receipt makes the mandate look less spent than it is. Pass them all, refused ones included. They count nothing, and keeping them keeps the chain whole.
- **One process per mandate.** Inside one `mandate()` block, checkouts running at the same time each reserve their total, so they can't overspend together. Two processes can't see each other's reservations. Run one process per mandate, or split the budget between processes with a mandate each.
- **Resolve unknown payments soon.** A `settlement_unknown` or `pending` payment counts at its maximum until `resolve()` records it. This is safe, but it holds budget the payment may never have used.
- **Build a `Budget` from cents.** AP2's own budget check counts `Budget.max`, a float, times 100, cut to whole cents. So a `Budget` of 19.99 allows 19.98. That is AP2's rule, not Provo's. Build the budget from cents, as `(cents + 0.1) / 100`, to get exactly what you meant.
- **No `Budget` without 2 decimals.** A `Budget` in a currency without 2 decimals, such as JPY or KWD, can't be counted right. `mandate()` refuses it, so use `AmountRange` alone there.
- **Name the payee as the mandate does.** `AllowedPayees` matches the checkout's merchant, its `merchant.id`. When the mandate names the business differently, say so on the payment: `payment(..., payee={"id": "M-1", "name": "Cat Store"})`. The instrument defaults to UCP's, `{"id": "ucp", "type": "ucp"}`. Pass `instrument=` when the mandate lists instruments.
- **Keep the agent's AP2 key apart from its receipt key.** The AP2 key signs closed mandates, so it can spend within the mandate. The receipt key only signs receipts. Store both like your other keys.
- **On `MandateViolation`, ask the user.** Don't retry with a smaller amount the agent made up. The user may give a new mandate.

**What the receipts don't show.** The receipts prove what this agent signed for and recorded, under its own key. They don't prove the rail charged that much; the `railReference` on each receipt is where to check. Nor do they show that nothing was left out. Keep the chain whole, and verify it.

**Checking a chain against its mandates, afterward.** Every receipt the user's mandate decided carries the mandate in `intent.mandate` (PRF §3.7), or keeps it beside the receipt ([Where the mandate goes](#where-the-mandate-goes)). That is the user's open mandate, signed by its issuer, and that payment's closed mandate, signed by the agent.

So the receipts check themselves, with the mandates kept beside them.

Anyone with the receipts, the agent's public key and the public keys of the issuers they trust can check that the agent stayed within each mandate. They need no secret, and no file from the agent but the receipts.

**The call.** `check_chain(receipts, issuer_keys=trusted_bank_keys)`, from `linkhash.provo.mandates.ap2`, returns one `MandateReport` per mandate the receipts claim. Each report has:

- `mandate`, the mandate's id, and `issuer`, the `kid` of the trusted key that signed it,
- `ok`, true when there's no violation, and `count`, its receipts,
- `spent`, `left` and `uses`,
- `violations` and `flags`, each a list of (receipt id, reason),
- `checked`, which of its limits were checked,
- `unchecked`, the receipts whose own checks weren't run because no mandate was inside and none was given beside.

Its arguments:

- `issuer_keys` is a JWK, a `JWKSet`, or a list of them.
- `mandates` is the presentations kept beside the receipts, `{receiptId: presentation}`, each one a `receipt.beside["mandate"]`. A receipt that resolves another is checked with the one given for that receipt.

A receipt under a mandate in another currency is a violation, since nothing is converted. Run `verify` first, so the receipts themselves are known to be whole and unedited.

**What it checks:**

- **The mandate itself.** Each receipt carries its mandate or is given it beside. The mandate hashes to the receipt's `mandateRef`, and an issuer you trust signed it.
  - A mandate given beside a receipt it wasn't made for is a finding, naming the receipt.
  - A receipt that names a mandate, with none inside and none given, is no finding. Its mandate checks aren't run, and the report says so in `unchecked`. Ask for the mandates of every receipt you're shown that names one: a claim nobody can show you was never checked.
- **The money limits, from what each receipt says was charged.** These are the most per payment, the budget, how many payments, and the mandate's dates. AP2's SDK counts `max_occurrences` but doesn't enforce `frequency`, so a `MONTHLY` mandate can be used twice in a month. They're counted the way `mandate()` counts. So an agent that lost track of its past receipts and overspent, such as two processes, shows up here.
- **Whom and with what, from each receipt's own closed mandate.** These are the payees and the instruments. The checkout isn't compared, and neither is `payment.reference`, since no receipt carries the open checkout mandate.

**As one of `verify`'s layers.** `verify(receipts, keys, checks=[UCPChecks(), MandateChecks(issuer_keys=…, mandates=…)])` stops at the first receipt that went beyond its mandate. A list given as `checks=` runs only those, so name each rail's checks you want beside it.

**From the command line.** `provo verify receipts.jsonl --receipt-signer-key agent.pub --mandate-issuer-keys banks.jwks` checks the chain, then each mandate. Checking mandates needs the AP2 SDK installed ([Install](#install)).

- **What it prints.** Per mandate, what was spent and what's left, and every receipt beyond it with its line number. It exits 1 if there's a violation. Spend over a budget is a flag, and exits 0 (below).
- **`--mandate-issuer-keys`** takes a JWKS file with several issuers, or a single JWK, and can be repeated. Without it, the command says how many receipts weren't checked against their mandates.
- **`--mandates mandates.jsonl`** gives the mandates kept beside the receipts, one JSON object per line: `{"receiptId": …, "mandate": the presentation}`. Without them, it says per mandate how many receipts were made under it with the mandate beside them and weren't checked.
- **`provo verify --help`** explains every option.

Here it runs on the receipts that [A UCP checkout under the user's mandates](#a-ucp-checkout-under-the-users-mandates)'s example saved, with the bank's key from [The bank's side](#the-banks-side):

<!-- example:ap2-check -->
```python
import json
import os
from pathlib import Path

from jwcrypto.jwk import JWK

from linkhash.provo import LocalSigner, verify
from linkhash.provo.mandates.ap2 import check_chain

receipts = [json.loads(line) for line in Path("ucp-receipts.jsonl").read_text().splitlines()]
agent = LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"])).public_key()  # the agent's public key
assert verify(receipts, [agent]).ok  # first: whole, unedited, the agent's, with every rail's own checks
for report in check_chain(receipts, issuer_keys=JWK.from_json(Path("bank.pub.jwk").read_text())):
    print(report.ok, "spent", report.spent, "left", report.left, "uses", report.uses, "violations", report.violations)
```
<!-- /example:ap2-check -->

It prints:

```text
True spent {'amount': '0.01', 'currency': 'USD'} left {'amount': '0.01', 'currency': 'USD'} uses 1 violations []
```

From the command line, here is the same check on a chain where two processes each paid 300 USD under one 500 USD budget. Neither saw the other's receipt. Receipt ids are shortened here:

```bash
provo verify receipts.jsonl --receipt-signer-key agent.pub --mandate-issuer-keys bank.jwk
```

```text
receipts file: receipts.jsonl
receipts: 2 in 1 chain        links: intact        signatures: all valid
first:   rcpt_01a1d76d80a2… (2026-11-14)    last: rcpt_01a1d76d80a6… (2026-11-14)
statuses: settled 2
result:  OK
mandate nnWKP04X36n8…: 2 receipts, issued by bank, spent 600 USD, 0 USD left, 2 uses
  checked: Budget, the mandate's dates (iat, exp)
  FLAGGED at line 2 (rcpt_01a1d76d80a6…): ap2: Cumulative spend 60000 exceeds budget limit 50000 (past spend: 30000): unless money came back outside Provo (provo.check_refunds)
  within it, unless the flags above are overspending
```

- **Spend over a budget is a flag, and the command exits 0.** Money may have come back outside Provo ([Money that came back: refunds and disputes](your-chain.md#money-that-came-back-refunds-and-disputes)).
- **Anything else beyond the mandate is a violation, and the command exits 1.** That is a receipt beyond its mandate in a way no refund explains, such as a payee the mandate doesn't allow, or a mandate that no issuer you trust signed. It's listed as `BEYOND IT at line …`.
- **A mandate a receipt names, with none inside and none given, isn't a violation.** The command says it wasn't checked, and exits 0.

**Passing what came back.** Without credits, the receipts can't tell overspending from money that came back outside Provo. That's why `check_chain` reports spend over a `Budget` in `flags`, not `violations`, and `ok` stays true.

- Run `check_refunds` ([Money that came back: refunds and disputes](your-chain.md#money-that-came-back-refunds-and-disputes)) and pass its credits: `check_chain(…, credits=report.credits())`, and `MandateChecks(…, credits=…)`. Spend still over the budget is then a violation, and what came back explains the rest.
- `mandate(…, credits=…)` gives the money back to the budget the same way, before a payment.

**Who checks a closed mandate.** On UCP, as AP2 orders it:

1. Your credential provider checks the payment mandate before it issues the payment token.
2. The token carries it on to the merchant's payment processor, which checks it again.
3. The business checks the checkout mandate ([A UCP checkout under the user's mandates](#a-ucp-checkout-under-the-users-mandates)).

ACP has no mandates. The card issuers Provo reads, Stripe Issuing and Lithic, have no field that carries one, as of stripe 17.0.0 and lithic 0.135.0. On those, your limits are a policy ([Your own limits](limits.md)).

## Reference

**`mandate(open_mandate, *, issuer_key, agent_key, receipts=(), checkout_mandate=None, credits=None)`** is a `with` block that yields `m`. Or pass it to `pay(..., mandates=m)`, alone or in a list with one per currency. Either way, it always goes through rails that have a policy.

| | |
|---|---|
| `m.spent` | charged under the mandate, plus what unresolved payments may have charged, in the mandate's currency (`None` for a mandate with no money limit, which has no currency) |
| `m.left` | what the `Budget` still allows, after what's spent and held, counted as AP2's own check counts it (`None` without a `Budget`) |
| `m.uses` | payments that count: settled or unresolved |
| `m.held` | what checkouts still running reserve, by idempotency key, in the currency's minor units (`{"trip-1": 30000}`: 300.00 USD) |
| `m.violations` | charges above what was authorized (money had already moved) |
| `m.id` | the open mandate's digest, the first part of `intent.mandateRef` |

- `m.covers("USD")` says whether it counts a currency.
- `checkout_mandate` is the user's open AP2 checkout mandate, which shops and which items, from the same issuer.
- `m.close_checkout(checkout_jwt)` closes it for one business-signed checkout. `ucp.mandates()` calls it for you ([A UCP checkout under the user's mandates](#a-ucp-checkout-under-the-users-mandates)).
- `credits` is money that came back on past payments outside Provo, such as refunds and won chargebacks, as `{receiptId: Money dict}`. `provo.check_refunds(...).credits()` gives it in that form. The budget gets it back.

**`ucp.mandates(shop, checkout, *, credential_provider)`** runs inside the `payment()` block. It runs your policies, then the user's mandates, for this signed checkout. It returns both closed mandates, `{"checkout_mandate": …, "payment_mandate": …}`: the payment mandate for `credential_provider`, your provider's id, and the checkout mandate for the business.

- Through `pay()`, `provo.ucp(…, credential_provider=…)` calls it, and gives your step the payment mandate.
- `ucp.MandateRequired` is raised for a signed checkout paid with no mandate, or before its mandates are closed.
- On an event loop, `await ucp.amandates(shop, checkout, credential_provider=…)` does the same, with each policy's engine awaited. `apay()` calls it.

**`payment(..., payee=None, instrument=None)`** takes the payee and instrument as the mandate names them ([What to check, and what Provo can't](#what-to-check-and-what-provo-cant)). `mandate_ref=` is for receipts outside a `mandate()` block; inside one it raises `ValueError`. `p.mandate` is this payment's whole presentation: the open payment mandate, then the closed one.

**The AP2 SDK's own quirks,** at the pinned commit:

- **Recurrence can't be signed.** Its SDK can't sign a mandate containing `AgentRecurrence`, because it dumps the frequency enum without converting it to text. Mandates from a real issuer arrive already serialized and work. To sign one yourself, build that constraint with `AgentRecurrence.model_construct(type="payment.agent_recurrence", frequency=...)`, as [The bank's side](#the-banks-side) does.
- **Budget units.** `Budget.max` is in whole currency units, but `AmountRange` is in minor units, cents.
