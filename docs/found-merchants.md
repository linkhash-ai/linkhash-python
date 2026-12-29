# A merchant your agent finds

Your config holds what you know when the app starts. A merchant the agent finds later, through a web search or because the user names it, gets a rail once it's chosen. A rail is one way of paying, such as a UCP checkout ([The rails](rails/README.md)).

1. `provo.discover(site, rails=rails)` asks each site whether it takes UCP checkouts. The site's own UCP profile says whether it does, and where.
2. `provo.setup()` takes a config you build at that moment, with an account of yours that one of the site's payment handlers takes.
3. Pass `setup()` your receipt signer, so the new rail's receipts join your chain. Pass it your policies too, so your budget still decides.

<!-- example:basics-found -->
```python
import json
from pathlib import Path

from linkhash import provo

saved = Path("found-receipts.jsonl")
receipts = [json.loads(line) for line in saved.read_text().splitlines()] if saved.exists() else []
budget = provo.policy(policy_id="hotels", budget={"USD": "0.05"}, receipts=receipts)

known = ["https://shop.example"]  # the shops your app is set up for
locked = provo.policy(policy_id="known-shops", merchant_allowlist=known)  # locked down: only the shops you set up
# what you know: every rail's config (Every rail at once), with UCP for your shop
rails = provo.setup("provo.json", policy=[budget, locked])

def keep(p):
    receipts.append(p.receipt.to_dict())
    with saved.open("a") as f:
        f.write(json.dumps(receipts[-1]) + "\n")

def this_payment():
    return {"idempotency_key": f"found-{len(receipts) + 1}", "prev_hash": receipts[-1]["receiptHash"] if receipts else None}

found = ["https://hotel-b.example", "https://blog.example"]  # what the agent's web search turned up
endpoints = {}
for site in found:  # each site's own UCP profile says whether it takes checkouts, and where
    for offer in provo.discover(site, rails=rails):
        if offer.rail == "ucp":
            endpoints[site] = offer.detail["endpoint"]
print(f"{len(endpoints)} of {len(found)} take UCP checkouts")  # the agent shows them, and the user picks one
chosen = "https://hotel-b.example"

yours = json.loads(Path("provo.json").read_text())

def rail_for_hotel(allowed):  # a rail for it, made now; your receipt key, so one chain
    return provo.setup(
        {
            "agent": {"name": rails.agent_name},
            "ucp": {"platform_profile_url": "https://agent.example/.well-known/ucp"},  # your platform's, as in your config
            "stripe": yours["stripe"],  # its handler is Stripe's: your Stripe account pays it, as in your config
        },
        signer=rails.signer,
        policy=[budget, allowed],  # your budget still decides, then which shops may be paid
    )

room = {
    "line_items": [{"item": {"id": "fares"}, "quantity": 1}],
    "payment": {"instruments": [{"id": "card-1", "handler_id": "stripe_payments", "type": "card", "selected": True}]},
}

try:
    with rail_for_hotel(locked) as hotel:  # under the lock you started with
        provo.pay(endpoints[chosen], options=provo.ucp(cart=room), rails=hotel, **this_payment())
except provo.PolicyBlocked as e:  # refused before anything was signed
    print(f"locked: {e}")
    keep(e.payment)
opened = provo.policy(policy_id="chosen-shops", merchant_allowlist=[*known, chosen])  # the user's pick, allowed
with rail_for_hotel(opened) as hotel:  # the rail again, with the policy that names it
    keep(provo.pay(endpoints[chosen], options=provo.ucp(cart=room), rails=hotel, **this_payment()))
print([(r["railDetail"]["rail"], r["outcome"]["status"]) for r in receipts])
print(provo.verify(receipts, [rails.signer.public_key()]).ok)
```
<!-- /example:basics-found -->

It prints:

```text
1 of 2 take UCP checkouts
locked: policy known-shops: merchant_not_in_allowlist
[('ucp', 'policy_blocked'), ('ucp', 'settled')]
True
```

**What the profile gives:**

- its checkout endpoint, `offer.detail["endpoint"]`;
- its payment handlers, `offer.detail["handlers"]`. Pay with one your credential step serves;
- its signing keys, in the profile itself.

The business signs its checkouts only under UCP's AP2 extension, and only when your platform's profile lists that extension too ([A UCP checkout under the user's mandates](mandates.md#a-ucp-checkout-under-the-users-mandates)).

In that case, read its keys from its profile (`/.well-known/ucp`), and write them in the new config as they are, under `business_public_keys`. They're public. Its signed checkouts are then checked against them. The example's platform is a plain one, so there's nothing to check.

**The lock is your policy.** Whether the agent may pay a merchant it found is your policy's call, not the rail's.

- A policy with a `merchant_allowlist`, the shops your app is set up for, refuses any other shop before anything is signed. The refusal is a receipt.
- To let the user add a shop, make a policy that names it too, and set up the rail with that policy, as the example does. A rail keeps the policy it was set up with.
- `setup()` and `attach()` ask for the policy by name, so no rail is made without one being said.

**Every rail, not just UCP.** No rail's config is tied to a merchant. A merchant found at run time is an argument of the call. The allowlist matches the payee's URL, origin, host or merchant id.

| Rail | The merchant, in the call | What says it takes the rail | What's per merchant |
|---|---|---|---|
| x402, MPP | its URL | its 402 | nothing |
| UCP | its business URL | its UCP profile | its keys and its payment handler |
| UCP over MCP | its endpoint, and `ucp.attach_mcp(…, business=url)`. An MCP checkout has no URL of its own, so without `business=` an allowlist refuses it | its UCP profile | the same |
| ACP | its checkout endpoint. For the config's Stripe token, also `merchant=`, its Stripe profile (`profile_…`) | nothing it publishes. `discover` offers it on your say (`evidence="caller"`) | its Stripe profile, and an API key if it gives you one (`auth=`, on a rail of its own) |
| Card | the merchant that charges it: `url`, and `merchant=` for its name | nothing. It's on your say, as with ACP | nothing |

**Close a rail you made for one merchant** when you're done with it. `hotel.close()` closes the clients it keeps, and their connection pools. Or make it with `with provo.setup(…) as hotel:`. Otherwise an agent that finds shops as it goes keeps a connection pool open for each one.

**One rail for many businesses.** A UCP client pays whatever business URL you give it. So your config's own rails can pay a found business too, when your credential step serves its payment handler.

- Its keys are checked only if you say how: `setup(…, business_public_keys=fn)`. `fn` gets the checkout's URL and returns its business's keys, from its profile, say. It is read once per payment.
- A business with keys, a handler or an API key of its own suits a rail of its own, as in the example.
