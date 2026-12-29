# Your own limits: `policy()`

A **policy** puts your own limits on the payments an agent makes, on every rail. A **rail** is one way of paying: x402, MPP, ACP, UCP or a card. A policy can set:

- a cap on each payment,
- a cap on each day,
- a budget over all payments,
- the merchants the agent may pay.

You make a policy once with `policy()`. Then you give it where your rails are set up, `provo.setup(config, policy=…)`, or where you attach a client, `attach(signer, client, policy=…)`. It decides every payment made through them.

This is the **Policy** of the specs' [vocabulary](../specs/provo-vocabulary.md), checked by the library in your process. A policy can also be one that LinkHash's policy engine, which isn't open yet, holds and decides outside your process. `policy(url=…)` makes that kind from the engine's address ([A policy engine decides: `policy(url=…)`](#a-policy-engine-decides-policyurl)).

Your policy decides every payment first. That includes the UCP checkouts that the user's AP2 mandate also decides: the policy is the umbrella over the mandate ([Your policy, and the user's mandate](#your-policy-and-the-users-mandate)).

## How it works

Here a policy is made once and given to the x402 client as it is attached. Three payments then go through it. The policy has a cap per payment and a budget, both in USDC.

<!-- example:policy -->
```python
import os

from eth_account import Account
from x402 import x402ClientSync
from x402.mechanisms.evm.exact import register_exact_evm_client
from x402.mechanisms.evm.signers import EthAccountSigner

from linkhash.provo import LocalSigner, PolicyBlocked, pay, policy
from linkhash.provo.rails.x402 import attach

saved = []                                            # your receipts: all of them, whatever policy made them
limits = policy(
    policy_id="briefings",                            # names it on each of its decisions
    max_per_tx={"USDC": "0.05"},                      # each limit in one currency, as the rail reports it
    budget={"USDC": "0.02"},                          # in all, over every payment this policy decides
    receipts=saved,                                   # what it spent before: required with a budget or a daily cap
)
agent_seed = bytes.fromhex(os.environ["PROVO_AGENT_SEED"])   # your stored receipt key
client = x402ClientSync()
register_exact_evm_client(client, EthAccountSigner(Account.from_key(os.environ["EVM_PRIVATE_KEY"])))
clients = [attach(LocalSigner(agent_seed), client, policy=limits)]   # the policy: given once, here

for key in ("brief-1", "brief-2", "brief-3"):
    prev = saved[-1].receipt_hash if saved else None
    try:
        p = pay(
            "https://api.example.com/data", rails=clients, agent_name="briefing-agent", idempotency_key=key, prev_hash=prev)
    except PolicyBlocked as e:                        # refused before anything was signed
        print("refused:", e)
        p = e.payment
    saved.append(p.receipt)                           # a refusal is a receipt too: save it, link on
print(limits.spent, limits.left)
```
<!-- /example:policy -->

At 0.01 USDC a request, the first two payments go through and the third is refused. The refusal first gives its reason as the receipt records it, `budget, remaining:0`, then the same in words. It prints:

```text
refused: policy briefings: budget, remaining:0 (0.01 USDC would pass the budget of 0.02 USDC, 0 USDC left)
{'USDC': '0.02'} {'USDC': '0'}
```

**Making and giving a policy:**

- **Made once, then given at setup or attach.** `policy()` makes the policy. Give it to `provo.setup(config, policy=limits)`, or to each client you attach yourself on any rail with `attach(signer, client, policy=limits)` ([Where each rail decides](#where-each-rail-decides)).
- **One object everywhere.** The policy is one object wherever you give it. It decides, holds and counts every payment made through those rails. A list of policies decides in the order given ([Several policies, and payments at once](#several-policies-and-payments-at-once)).
- **It's required.** `setup()` and every rail's `attach()` ask for `policy=` by name. Leaving it out is a `TypeError`. To pay with no policy, say so: `policy=provo.NO_POLICY`.
- **A payment takes none.** `pay()`, `apay()` and `quote()` have no `policy=` argument, and a policy can't be opened as a block. A payment is decided by the policy its rails were set up or attached with, so no call can leave it out.

**What it decides, and how:**

- **Before anything is sent.** Each rail asks the policies at the point where it first knows the most it can charge ([Where each rail decides](#where-each-rail-decides)). A refusal stops the payment there. Nothing is sent, and nothing is signed either, except a payment channel's deposit: with your own key, the SDK signs it before the policies can read what it moves. The receipt is `policy_blocked` and names the decision, and the block raises `PolicyBlocked`.
- **Each limit in one currency.** Write a limit as `{"USDC": "20"}`, with the currency as the rail reports it (`USDC`, `pathUSD`, `USD`) and the amount as a string. A payment is checked only against the limits in its own currency, and nothing is ever converted. A USDC payment doesn't count against a USD budget.
- **A currency with no limit is refused.** When a policy has money limits, a payment in a currency none of them names is refused with `currency_mismatch`.
- **Two currencies are two limits.** A policy never pegs one currency to another. `budget={"USD": "20", "USDT": "20"}` lets the agent spend 20 USD on cards and checkouts, and separately 20 USDT on-chain. That is 40 dollars' worth in all, while USDT holds its peg.
- **Crypto is the policy's alone.** No crypto rail carries a mandate, and a mandate never counts a token, so `mandate()` refuses a mandate in a token.

  A USDC payment is decided by your policy even when the user's USD mandate is given ([Everywhere else, your policy decides](mandates.md#everywhere-else-your-policy-decides)). `budget={"USDC": "20"}` caps USDC payments, and the mandate keeps deciding the UCP checkouts that carry it.

**The rules, and what each refusal says:**

| Rule | What it limits | Reason on a refusal |
|---|---|---|
| `max_per_tx` | The most one payment can charge. "tx" means a payment here, not an on-chain transaction | `per_tx_cap` |
| `max_per_day` | The total for a calendar day in UTC, as card issuers count it | `daily_cap` |
| `budget` | The total over every payment this policy decided | `budget` |
| `merchant_allowlist` | Whom the agent may pay: hosts, origins, URLs or merchant ids | `merchant_not_in_allowlist` |

- **Allowlist matching.** Entries match exactly, ignoring case. They are matched against whom the agent asked to pay, never against what the seller says about itself.
- **What's left.** The reasons `daily_cap` and `budget` are followed by what's left, as in `remaining:0.05`.

**What it gives back:**

- `limits.spent` is what its payments count, per currency.
- `limits.held` is what its payments running now have set aside.
- `limits.left` is the least left of its budget and its daily cap, per currency, with what's held taken off. It is `None` for a policy with your own decider, whose rules Provo can't read.

**On the receipt.** The receipt's verdict lists every decision about the payment, in the order made (PRF §3.8):

1. the rail's own controls, such as the x402 SDK's spend controls or pympp's `max_amount`,
2. each policy,
3. the user's mandate, where one came in ([AP2 mandates](mandates.md)).

Each policy's decision names the policy (`policyId`). When a policy in your process allows a payment, its decision has `policyMode: "local"` and carries a **decision token**.

The token is the policy's signed record of that one allow, tied to the receipt's intent and offer by their hash. `verify` checks each token against the receipt ([Checking receipts](your-chain.md#checking-receipts)). [What a local policy can't guarantee](#what-a-local-policy-cant-guarantee) says what the token proves.

## Your policy, and the user's mandate

Your policy is the umbrella over every payment, on every rail. The user's **AP2 mandate** is their signed permission to spend ([AP2 mandates](mandates.md)). It decides only one kind of payment: a UCP checkout under UCP's AP2 extension. There it decides after your policy, in its own currency.

Everywhere else your policy decides alone. A mandate never decides without a policy: given alone, the payment is refused.

Where both decide, a payment goes ahead only if both allow it, so the lower limit wins:

| Your policy | The user's mandate | A $5 payment | A $20 payment |
|---|---|---|---|
| `max_per_tx={"USD": "10"}` | up to $50 per payment | paid | refused by the policy |
| `max_per_tx={"USD": "10"}` | up to $3 per payment | refused by the mandate | refused by the policy |

The receipt's verdict says which one refused:

- **The policy is checked first.** A $20 payment is the policy's refusal, and the mandate isn't asked. Its verdict has your policy's `deny` alone.
- **A mandate's refusal comes after the policy's allow.** A $5 payment the mandate refuses has your policy's `allow`, then the mandate's `deny`. It raises `MandateViolation`, a kind of `PolicyBlocked`.

The policy judges payments, not the mandate. A mandate of $50 per payment isn't refused under a $10 policy; it just never pays more than $10. Provo has no rule about mandates themselves, such as refusing one whose limits are over yours.

## Where each rail decides

| Rail | Decided at | At the most it can charge |
|---|---|---|
| x402 | the SDK's before-payment hook, after its own spend controls | the price (`exact`), or its maximum (`upto`) |
| x402 batch settlement | each deposit, once the SDK has signed it and before it is sent. With a vault that signs for the agent, before it is signed | the deposit. Vouchers aren't decided: they spend from the deposit |
| MPP charge | pympp's choice of the challenge to pay | the challenge's amount |
| MPP session | each deposit, the opening one and each top-up, as it leaves for the seller | the deposit. pympp signs it first, unless a vault signs for the agent, and only the seller can broadcast it, so a refused one moves nothing. Vouchers aren't decided: they spend from the deposit |
| ACP | `delegate_payment`, before the token is issued; else `complete` | the allowance's `max_amount`; else the session's total |
| UCP | the tokenizer's call, before the token is issued; else `complete`, or `ucp.mandates()` | the token's usage limit; else the checkout's total |
| Cards | `cards.issue`, `cards.use` or `cards.paying_with`, before the card is used | the card's limit (a card with no limit is refused) |

A quote is decided too, at the same point. That covers `provo.quote` and each rail's `quote`. A quote holds nothing and issues no token, and `quote.verdict` says what the policies would answer.

**Every rail under one policy.** One policy object decides, holds and counts every payment made through the rails it was given to. That holds on any rail, with each currency counted on its own.

- **Through `setup()`.** [A trip on every rail, under one budget](every-rail.md#a-trip-on-every-rail-under-one-budget) does this with `setup(policy=limits)` and `pay()`.
- **With clients you attach yourself.** Give the one policy to each `attach()`, as [The same trip, by hand](every-rail.md#the-same-trip-by-hand) does. The policy then decides what `pay()` and `apay()` pay through those clients. It also decides the calls you make yourself in a `payment()` block, as for a checkout or a card:

```text
data = x402.attach(signer, client, policy=limits)
shop = ucp.attach(signer, http, policy=limits)

pay("https://api.example.com/data", rails=[data], ...)  # x402: pay() makes the payment

with payment(...) as p:  # a checkout or a card: your calls, decided by the client's policy
    check_out(shop)
```

Refused payments are receipts too, with the status `policy_blocked`. Keep them, linked, so the chain stays whole. They count nothing.

## Several policies, and payments at once

Policies stack, for limits at different scopes. An organization's limits can sit over an agent's, or a run's budget over each task's caps.

- **Give a list.** Pass `setup()` or `attach()` a list of policies, in the order they decide.
- **In order.** A payment is checked by the first policy, then the next, until one refuses or none are left.
- **No repeats.** The same policy twice in a list is a `TypeError`.

**When one payment uses two clients.** A checkout can go through two clients of yours: the shop's, and the one that gets the payment credential, such as a handler's tokenizer or your payment provider. Each was attached with its own `policy=`. If those differ, **every policy of both clients decides the payment**:

1. The first client to ask decides with its policies.
2. When the second client takes part, the policies only it has decide too, on the same amount.

So nothing you attached is skipped, and the payment can only be held to more limits, never fewer. Two policies on one payment is rarely what was meant, so Provo logs a warning that names the policies:

```text
WARNING payment k-1 goes through clients attached with different policies: every one of them decides it (tokens, shop). Attach the clients of one payment with the same policy to say what you mean
```

Attach the clients of one payment with the same policy, or the same list, and there is nothing to warn about. A client attached with `provo.NO_POLICY` beside one with a policy counts as different. The policy still decides, and the warning says so.

<!-- example:policy-list -->
```python
import json
import os
from pathlib import Path

from eth_account import Account
from x402 import x402ClientSync
from x402.mechanisms.evm.exact import register_exact_evm_client
from x402.mechanisms.evm.signers import EthAccountSigner

from linkhash.provo import LocalSigner, PolicyBlocked, pay, payment, policy
from linkhash.provo.rails.x402 import attach

saved = []
run = policy(policy_id="run", budget={"USDC": "0.02"}, receipts=saved)  # the whole run's budget
task = policy(policy_id="task", max_per_tx={"USDC": "0.05"})  # each task's cap

client = x402ClientSync()
register_exact_evm_client(client, EthAccountSigner(Account.from_key(os.environ["EVM_PRIVATE_KEY"])))
signer = LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"]))
session = attach(signer, client, policy=[task, run])  # in the order they decide: task first, then run
URL = "https://api.example.com/data"


def prev():
    return saved[-1].receipt_hash if saved else None


p = pay(URL, rails=[session], agent_name="nested", idempotency_key="n-1", prev_hash=prev())
saved.append(p.receipt)  # through pay(): task decided first, then run

for key in ("n-2", "n-3"):  # the same in blocks of your own: the client's policies decide
    try:
        with payment(agent_name="nested", idempotency_key=key, prev_hash=prev()) as p:
            session.get(URL)
    except PolicyBlocked as e:  # the third is over the run's budget: refused before signing
        print("refused:", e)
    saved.append(p.receipt)

for r in saved:  # each policy's decision, in the order made
    print(r.status, [d["policyId"] for d in r.to_dict()["verdict"]["decisions"] if d["policyId"]])
Path("nested.jsonl").write_text("".join(json.dumps(r.to_dict()) + "\n" for r in saved))  # kept, as you would
```
<!-- /example:policy-list -->

At 0.01 USDC a request, the run's budget covers two. It prints:

```text
refused: policy run: budget, remaining:0 (0.01 USDC would pass the budget of 0.02 USDC, 0 USDC left)
settled ['task', 'run']
settled ['task', 'run']
policy_blocked ['task', 'run']
```

- **The first refusal stops it.** The receipt names that decision. The policies before it, which allowed the payment, give back what they held.
- **Each policy sets the amount aside as it decides.** An allow keeps the amount held until the payment ends. Any other answer gives it back at once. Once the payment ends, the policy counts what the payment did instead ([What it counts: your receipts](#what-it-counts-your-receipts)).
- **Payments at once can't overspend one object.** The holds belong to the policy object. Payments that one object decides at the same time, in asyncio tasks or threads, are each decided with the others' amounts set aside.
- **Its lock is brief.** The policy holds its lock only while it sets amounts aside or gives them back. It never holds it while its rules or your engine decide. Those decide from a copy of what it counts, taken as the payment's amount was set aside, so no payment's decision waits for another's.
- **It works from any thread.** The policy belongs to the rails it was given to, not to the code around a call. A payment made through them from a thread or an asyncio task is decided all the same.
- **Holds don't cross objects or processes,** even with the same `policy_id`. Two objects of one policy deciding at once each see the other's payments only once those are in the receipts they were made with ([What it counts: your receipts](#what-it-counts-your-receipts)).

  Give payments that run at once one object, and run each policy in one process at a time. Or keep the policy's receipts in a shared store under your own lock.
- **One policy or two.** One `policy()` with several rules decides the same payments as the same rules split over several policies. Several policies are for limits that differ in scope or owner. One policy records one decision and, on a refusal, every rule broken. Several record one decision each, and stop at the first that refuses.

## What it counts: your receipts

Provo keeps nothing between runs. So `budget` and `max_per_day` count from `receipts=`, the receipts you kept, which they require.

Pass your whole chain:

- **A policy counts only its own payments,** the receipts that carry one of its decisions. Two policies never count each other's.
- **The same `policy_id` shares one history.** Policies made with the same `policy_id`, one after another or in another run, count the same payments.

What each receipt counts:

| Receipt | Counts |
|---|---|
| `settled` | what it charged (`amountSettled`) |
| `pending`, `settlement_unknown`, until something resolves it | the most it may have charged (`intent.maxMoney`) |
| `pending` for a person's approval (`human_approval`) | nothing: nothing was sent |
| a payment channel's deposit (`escrowed`), the opening one and each top-up | what moved into escrow, once |
| a channel's requests and settlements | nothing more: their money moved with the deposit |
| `released`, a channel's unused rest coming back | taken off again, when one policy decided every deposit the channel had. With deposits under several policies, whose money came back can't be told, so each keeps counting what it deposited |
| `failed` · `credential_invalid` in MPP's push mode (`railDetail.mode: "push"`, its transfer in `railDetail.txHash`): the seller refused it after the transfer moved | the offer's amount: the seller has the money, so its hold is kept, as spent ([MPP](rails/mpp.md)) |
| any other `failed`, `policy_blocked`, `cancelled` | nothing |

One place decides this for every rail: the end of the payment's block. When a payment ends, the receipt's status says what stays counted. The one exception is in the table above: a failed payment whose money moved anyway.

Here the policies are made again from the receipts that [Several policies, and payments at once](#several-policies-and-payments-at-once)'s example kept. Each policy counts only the payments it decided:

<!-- example:policy-counts -->
```python
import json
from pathlib import Path

from linkhash.provo import policy

receipts = [json.loads(line) for line in Path("nested.jsonl").read_text().splitlines()]
run = policy(policy_id="run", budget={"USDC": "0.02"}, receipts=receipts)  # decided all three
other = policy(policy_id="other", budget={"USDC": "0.02"}, receipts=receipts)  # decided none
print(run.spent, run.left, other.spent, other.left)
```
<!-- /example:policy-counts -->

The refused payment counts nothing. It prints:

```text
{'USDC': '0.02'} {'USDC': '0'} {} {'USDC': '0.02'}
```

- **A resolution counts in place of the receipt it resolves.** That covers `resolve()`, `resolve_channel()` and `resolve_session()`.
- **Money that came back outside Provo** comes off when you pass it. Refunds and chargebacks go in `credits=`, as `provo.check_refunds(...).credits()` gives them ([Money that came back: refunds and disputes](your-chain.md#money-that-came-back-refunds-and-disputes)).

**Read once, when it's made.** A policy reads `receipts=` and `credits=` when `policy()` makes it. After that it counts only the payments it decides itself. So a policy you keep across many payments doesn't see what happens outside them:

- another process's payments,
- a refund you look up later,
- a resolution you write with `resolve()`. A pending payment it counted at its `maxMoney` stays counted that way.

When your receipts have changed outside the policy, make the policy again from them. Then set up or attach your rails again with the new one, because rails keep the policy they were given.

## Your own engine, and the decision where you sign

`decider=` puts your own decision in place of the built-in rules. A **decider** is anything with `decide(request) -> Decision`.

The `DecisionRequest` carries:

- the payment as its receipt will carry it: `intent`, `offer`, the rail, the agent and the idempotency key,
- what the policy counts already: `spent`, `spent_today` and `held`,
- `quote`, which is true when it decides a quote.

A decider may also have `record(receipts)`, which gets each block's receipts after the block ends.

LinkHash's policy engine isn't plugged in here. It is reached by its address ([A policy engine decides: `policy(url=…)`](#a-policy-engine-decides-policyurl)).

Here are four deciders: one that allows, one that asks a person, a trial rule in shadow mode, and one that fails:

<!-- example:policy-engine -->
```python
import os
from decimal import Decimal

from eth_account import Account
from x402 import x402ClientSync
from x402.mechanisms.evm.exact import register_exact_evm_client
from x402.mechanisms.evm.signers import EthAccountSigner

from linkhash.provo import ApprovalRequired, Decision, LocalSigner, PolicyBlocked, pay, policy
from linkhash.provo.rails.x402 import attach

URL = "https://api.example.com/data"


def session_under(limits):
    """An x402 client of its own for this policy: a client keeps the policy it was attached with."""
    client = x402ClientSync()
    register_exact_evm_client(client, EthAccountSigner(Account.from_key(os.environ["EVM_PRIVATE_KEY"])))
    return attach(LocalSigner(bytes.fromhex(os.environ["PROVO_AGENT_SEED"])), client, policy=limits)


class Quota:
    """Your rules: a person approves any payment over ask_above."""

    def __init__(self, ask_above):
        self.ask_above = Decimal(ask_above)

    def decide(self, request):
        if Decimal(request.intent["maxMoney"]["amount"]) > self.ask_above:
            return Decision("ask", ("over_quota",), policy_version=3)
        return Decision("allow", policy_version=3)


class Trial:
    """A rule you're trying out: its answer is recorded, never enforced."""

    def decide(self, request):
        return Decision("deny", ("would_block",), policy_version=1, policy_mode="shadow")


class Broken:
    def decide(self, request):
        raise TimeoutError("the policy service didn't answer")


saved = []
for key, engine in (("q-1", Quota("0.05")), ("q-2", Quota("0.005")), ("q-3", Trial()), ("q-4", Broken())):
    session = session_under(policy(policy_id="org/spend", decider=engine))
    try:
        p = pay(
            URL, rails=[session], agent_name="org-agent", idempotency_key=key,
            prev_hash=saved[-1].receipt_hash if saved else None)
    except (ApprovalRequired, PolicyBlocked) as e:  # asked or refused: nothing was signed
        p = e.payment
    saved.append(p.receipt)
    d = p.receipt.to_dict()["verdict"]["decisions"][-1]  # the engine's decision
    print(key, p.receipt.status, d["kind"], d["reasons"], d["policyMode"], d["decisionToken"] is not None)
```
<!-- /example:policy-engine -->

At 0.01 USDC a request, the first payment goes through and the second waits for a person. The third goes through even though its trial rule says no, and the fourth is refused. It prints:

```text
q-1 settled allow [] local True
q-2 pending ask ['over_quota'] local False
q-3 settled deny ['would_block'] shadow False
q-4 policy_blocked deny ['engine_error: TimeoutError'] local False
```

- **It fails closed.** A decider that raises, or answers anything but a `Decision`, refuses the payment with `engine_error` or `engine_answer_invalid`.
- **`ask` waits for a person.** It stops the payment for a person's approval. Nothing is sent, the receipt is `pending` (`human_approval`) and names the decision, and `pay()` or the block raises `ApprovalRequired`. Paying it once approved is a new block, which your decider then allows. Record the approval in it and use it once.
- **A quote asks too.** `provo.quote` and a rail's `quote()` ask each policy what it would decide, with `request.quote` set to true. They sign, hold and pay nothing. A decider with side effects, such as an approval used once, a count of its own or a message to a person, should leave them for the payment.
- **`policy_mode="shadow"` tries a rule before enforcing it.** The decision is recorded but doesn't count. A shadow decision holds nothing, and the library issues no token for it, though a service's may carry its own. The receipt's verdict is what the other decisions combine to.
- **It decides outside the policy's lock, from a copy.** The policy sets the payment's amount aside and copies what it counts, then asks your decider. `request.held` is the policy's other payments running now; this payment's amount is set aside but not in it.

  So a slow decider holds up only its own payment. Other payments under the policy are decided meanwhile, with its amount set aside, and get the amount back if your decider says no.
- **From asyncio, a decider doesn't hold the loop.** Under `apay()`, or through an async client you attached, a decider that has only `decide()` runs on a thread. One that also has `async def adecide(request)` is awaited. One exception: an MPP session's deposit that a vault signs or checks is decided inside the SDK's signer, on the loop ([In production](production.md)). Give your decider a timeout either way.
- **A decider that keeps its own counts,** such as a service you run, sets each payment aside on its side as it decides. `record(receipts)` gives it each block's receipts after the block ends, so it can count the payment or give it back.

  Give what it sets aside an expiry too, in case the agent stops before a payment's block ends. LinkHash's policy engine works differently: it is sent no receipts ([A policy engine decides: `policy(url=…)`](#a-policy-engine-decides-policyurl)).
- **A policy service's own decision** carries its `decision_id`, `policy_mode="enforce"` and its own token. The library issues a token only in local mode. A service's decision may also name its own policy with `policy_id`. The decision is then recorded under that name, in place of the one `policy()` was given, and is the service's to count.

**What was decided, during the payment.** While a payment runs, `provo.decided()` gives what was decided about it: the verdict so far, every decision with its token, and the intent and offer they decided on. It's for code that the rail's SDK calls inside the block, such as a wallet that signs through a vault ([What a local policy can't guarantee](#what-a-local-policy-cant-guarantee)).

## A policy engine decides: `policy(url=…)`

**LinkHash's policy engine** is a hosted service, apart from the agent, and isn't open yet ([With LinkHash's services](services.md)). [Join the waitlist](https://www.linkhash.ai/#join) and we'll notify you when it's ready. It holds **one policy for each group of agents**, written and signed by the group's people, and decides each payment an agent of the group puts to it.

`policy(url=…)` makes that policy yours to give, from the engine's address, in place of limits in your code. The library alone reaches the engine, with nothing more to install. It speaks to it over an open protocol ([the protocol](../specs/linkhash-service-protocol.md)).

The engine has to know which agent is asking, so `policy(url=…)` takes three settings beside the address. Keep them in your config, in a `policy` section beside your rails:

<!-- config:policy.json -->
```json
{
  "agent": {"name": "briefing-agent", "receipt_signing_key": {"env": "PROVO_AGENT_SEED"}},
  "x402": {"networks": [{"network": "eip155:84532", "payer_key": {"env": "EVM_PRIVATE_KEY"}}]},
  "policy": {
    "url": "https://policy.example.com",
    "enrollment_token": {"env": "PROVO_ENROLLMENT_TOKEN"},
    "instance_key": "keys/instance.json",
    "instrument": "research-wallet"
  }
}
```

- `url` is the engine's address. One with a path, such as `https://example.com/engine`, is used as given.
- `enrollment_token` is the token the engine's people issued for this agent, here read from an environment variable. It is read only when this copy of the agent has to enroll: once, the first time it runs.
- `instance_key` is the file this copy of the agent makes its own key in, the first time it runs, and keeps it in. Give each running copy a file of its own.
- `instrument` is what pays, as the engine names it: an instrument's id, a wallet as `{"address", "network"}`, or one for each rail (`{"x402": …, "card": …}`).

The section takes no other setting, and `setup()` refuses one it doesn't know. Then the policy is one line, and it's given to `setup()` like any other:

<!-- example:policy-url -->
```python
import json
import urllib.request

from linkhash import provo
from linkhash.core.engine_key_history import engine_key_history

ENGINE = "https://policy.example.com"
limits = provo.policy(url=ENGINE, config="policy.json")  # the engine's policy for this agent
rails = provo.setup("policy.json", policy=limits)
p = provo.pay("https://api.example.com/data", rails=rails, idempotency_key="brief-1", prev_hash=None)
d = p.receipt.to_dict()["verdict"]["decisions"][-1]  # the engine's decision
print(limits.policy_id, p.receipt.status, d["kind"], d["policyId"], d["policyMode"], d["decisionToken"] is not None)
with urllib.request.urlopen(ENGINE + "/v1/jwks") as published:  # the engine publishes its keys to anyone
    engine = engine_key_history(json.load(published))  # the only keys its decisions may be issued by
print(provo.verify([r.to_dict() for r in p.receipts], [rails.signer.public_key()], policy_service_keys=engine).ok)
```
<!-- /example:policy-url -->

The engine allows the payment, and its signed approval is on the receipt, under the engine's own name for the group's policy. `verify()` takes your receipt keys, and the engine's keys as `policy_service_keys=`. A decision that the receipt says the engine made, in `enforce` or `shadow` mode, checks only against those keys, so an agent can't sign one itself. It prints:

```text
acme/research settled allow acme/research enforce True
True
```

**Giving the settings:**

- **In the config, or to `policy()`.** `policy(url=…, enrollment_token=…, instance_key=…, instrument=…)` takes the same settings in code. One given to `policy()` wins over the config's. In code, `enrollment_token` may be a function that returns the token, `instance_key` a store of the instance's keys where your other keys are (a `linkhash.core.services.InstanceKeys`, such as a KMS's) in place of a file, and `instrument` a function of the `DecisionRequest` that returns one.
- **Which config section is read.** The `policy` section is read from `config=`, or from the file `setup()` would find. It is read only when its `url` is the address you gave, so what it holds is never sent to another engine.

**How it decides:**

- **The engine alone decides.** The parameters of a policy of your own don't apply with an address. `policy()` refuses them beside `url=` with a `TypeError` that names each: `max_per_tx`, `max_per_day`, `budget`, `merchant_allowlist`, `receipts`, `credits`, `decider` and `policy_id`. So no limit written beside the address can seem to decide:

  ```text
  TypeError: policy(): max_per_tx=, budget=, receipts= don't apply with url=, where the policy engine alone decides (to keep limits of your own as well, make them a second policy and give both: setup(policy=[yours, the engine's]))
  ```

  The log says who decides, at `INFO`, once the policy is made.
- **To keep limits of your own as well, make them a second policy.** Give both, as in `setup(config, policy=[mine, limits])`. Each decides in the order given, and the first refusal stops the payment ([Several policies, and payments at once](#several-policies-and-payments-at-once)). The engine is asked only about what yours allowed.
- **Make the policy once.** The engine is asked as the policy is made, so make it once and set up your rails with it. A setup the engine turns away raises `IntegrationError` there, with the engine's own `code`. [The protocol](../specs/linkhash-service-protocol.md#133-the-engines-codes) lists the codes.
- **An engine out of reach at setup.** An engine that can't be reached is logged, and the policy is made all the same. It refuses every payment until the engine answers.
- **It fails closed.** Nothing is sent when the engine can't answer, turns the setup away, or gives a verdict that isn't signed with a key the engine publishes.
- **An engine that can't answer decided nothing.** The payment raises `PolicyUnavailable`, a `PolicyBlocked`. Its receipt is `failed` with `policy_unavailable`, and its next step is `retry_later`. Pay again under the same idempotency key once the engine is back.
- **The other two are refusals.** They are `policy_blocked`, with the reason `engine_error: IntegrationError` or `engine_error: PolicyServiceError`. Fix the setup; the log has the engine's own words.
- **The engine keeps the counts.** It is sent no receipts and no figures, so nothing your agent says about its own spending is used. `limits.spent` and `limits.held` are this run's payments only, for your own display, and `limits.left` is `None`.

**On the receipt, and checking it:**

- **The decision names the engine's policy** as the engine names it, in `policyId`. Here that is `acme/research`. It has `policyMode: "enforce"`, the engine's own `decisionId`, its policy's version, and the engine's signed token, on a refusal or an ask as on an allow.
- **`verify` checks that token against the engine's keys,** given as `policy_service_keys=` apart from your receipt keys. Read the keys the engine publishes at `GET /v1/jwks` with `linkhash.core.engine_key_history.engine_key_history()`, as the example does. Each key comes with its history. Reading them needs no enrollment, so whoever checks your receipts can read them too.
- **A replaced engine key still checks what it signed before.** A token by a key the engine retired checks only when it was issued before the retirement and lasts no longer than 300 seconds. A token by a key that leaked never checks.
- **Only the engine's keys count.** An `enforce` decision whose token any other key issued, your own among them, fails. Whoever checks your receipts takes the engine's keys from the engine, not from you.

**What it doesn't change.** An agent that still holds its wallet's key is stopped by the engine only in what goes through Provo. [What a local policy can't guarantee](#what-a-local-policy-cant-guarantee)'s first limit stands until LinkHash's hosted vault, which isn't open yet ([join the waitlist](https://www.linkhash.ai/#join)), holds the keys, with `vault(url=…, policy=limits, …)` ([Your keys, and where they should live](production.md#your-keys-and-where-they-should-live)).

**When the engine asks a person.** A policy can ask for a person's approval, and `pay()` then raises `ApprovalRequired`. Nobody tells the agent when a person has answered, so the agent asks:

- `limits.wait_for_answer(asked, timeout=…)` waits for the answer.
- `limits.asked(asked)` reads it without waiting.

Here the same agent is started again and pays something the policy asks about. It has its key now, so it needs no token:

<!-- example:policy-url-ask -->
```python
from linkhash import provo

URL = "https://api.example.com/data"
limits = provo.policy(url="https://policy.example.com", config="policy.json")
rails = provo.setup("policy.json", policy=limits)
try:
    p = provo.pay(URL, rails=rails, idempotency_key="brief-2", prev_hash=None)
except provo.ApprovalRequired as asked:  # the engine asks a person: nothing was signed
    waiting = asked.payment.receipt  # pending (human_approval): a receipt too, so save it and link on
    print(waiting.status, limits.asked(asked)["state"])
    answer = limits.wait_for_answer(asked, timeout=600)  # the engine holds the call until a person answers
    print(answer)
    if answer == "approved":  # pay again under the same key: the engine decides it as approved
        p = provo.pay(URL, rails=rails, idempotency_key="brief-2", prev_hash=waiting.receipt_hash)
        print(p.receipt.status)
```
<!-- /example:policy-url-ask -->

A person approves while it waits. It prints:

```text
pending waiting
approved
settled
```

- **The answer is one word.** It is `approved`, `refused`, `lapsed`, `used` or `waiting`.
  - `lapsed`: nobody answered in time, or the approval wasn't used in time.
  - `used`: the approval already let its one payment through.
  - `waiting`: your `timeout` ran out first.

  The answer says no more than a refusal does: not who answered, nor what they wrote.
- **It's a notice, never a permission.** Nothing here approves or pays. On `approved`, pay the same thing again under the same idempotency key. The engine decides the payment then, and that is when it's paid. A seller that quotes again meanwhile changes nothing.
- **A refusal stands.** Trying a refused payment again is refused with `approval_refused`, and nobody is asked a second time.
- **Waiting can take hours.** Work that can wait that long sets the payment aside and reads `limits.asked(...)` later, from any copy of the agent. The decision's id is on the pending receipt.

## What a local policy can't guarantee

A policy in your process stops the payments your own code makes through Provo. It doesn't contain an agent that's been compromised, or code that pays some other way. Four limits follow from where the policy and the keys are:

- **The policy runs inside the agent.** It checks every payment made through an attached client, inside a block. A payment made any other way isn't checked: the wallet key used directly, another HTTP client, or a process without the policy. A compromised or buggy agent can skip it.
- **A local signer is a key in the agent's process.** `LocalSigner` signs receipts with a key your code holds, and whoever holds it can sign any receipt. So a chain proves what that key says happened, and that nothing before its newest receipt was changed, dropped or forged since. It doesn't prove the agent couldn't lie.
  - Keep the seed where you keep secrets.
  - Or sign through a remote signer, which keeps the key out of the process: a KMS or HSM behind the `RecordSigner` interface. Give it as `setup(signer=…)`, or as `"receipt_signing_key": {"signer": …}` with `setup(keyed_signer=…)`.
- **A self-issued decision token proves no more than its receipt.** In local mode, the token is signed with the agent's own key, the receipt's key. `verify` checks that it's consistent: the same decision, the same intent and offer, and the payment sent before the token expired.

  It doesn't check that anyone else approved the payment. A token proves an independent approval only when a policy service issues it with its own key, as a policy engine does ([A policy engine decides: `policy(url=…)`](#a-policy-engine-decides-policyurl)). A self-issued token binds a payment only where a vault refuses to sign without a trusted issuer's token.
- **The payment keys are in the agent too, unless a vault holds them.** With a local policy, the wallet that signs payments is yours, set up in each rail's SDK in the agent's process. Nothing outside the agent refuses to sign a payment without a valid decision token.
  - A **vault** reached by its URL holds the payment keys outside the agent. It signs only what a policy engine approved, never a local policy's token, which the agent could mint for any payment.
  - So `vault(url=…)` is refused unless its policy is `policy(url=…)` ([Your keys, and where they should live](production.md#your-keys-and-where-they-should-live)).

And three about counting:

- **Holds are the policy object's, in memory** ([Several policies, and payments at once](#several-policies-and-payments-at-once)). Two objects of one policy, or one policy run by two processes at once, can overspend it between their saves. And a policy reads its receipts once, when it's made ([What it counts: your receipts](#what-it-counts-your-receipts)).
- **It counts only the receipts you pass.** A receipt missing from `receipts=` isn't counted. `verify` catches a receipt missing from a chain, a gap, but not a chain you didn't pass.
- **A day is the calendar day in UTC**, not the last 24 hours.

## Reference

| Call | What it does |
|---|---|
| `policy(*, policy_id, max_per_tx=, max_per_day=, budget=, merchant_allowlist=, receipts=, credits=, decider=)` | A policy. Give it to `setup()` or to a rail's `attach()` as `policy=`, alone or in a list in the order they decide. Every argument is a keyword. Raises `ValueError` for rules it can't read, no rules at all, or a budget or daily cap without `receipts=`. Raises `TypeError` for an amount given as a float or a bool (`1.5`), rules beside `decider=`, a decider with no `decide()`, or parameters that don't go together: a policy of your own's beside `url=`, or the engine's without it |
| `NO_POLICY` | What to give `setup()` or an `attach()` as `policy=` to pay with no policy, said outright. Leaving `policy=` out is a `TypeError` |
| `policy(*, url, instance_key=None, enrollment_token=None, instrument=None, config=None)` | The policy LinkHash's policy engine holds for this agent's group, by the engine's address. A setting not given is read from the config's `policy` section, when its `url` is this address. Raises `ValueError` for an address that isn't one, a setting it can't read, or no `instance_key` or `instrument` anywhere, and `IntegrationError` for a setup the engine turns away. The arguments of a policy of your own raise `TypeError` beside `url=`, each named, and so does an engine's setting without `url=` |
| `limits.asked(about, wait=0)`, `limits.wait_for_answer(about, timeout)` | What became of a payment the engine asked a person about. These belong to the policy's engine: a policy engine's, or your own decider's when it has `asked()` and `wait_for_answer()`. Any other raises `TypeError`. `about` is the `ApprovalRequired`, its payment, or the decision's or the ask's id. `asked` returns `{"askId", "state", "expiresAt"}`. `wait_for_answer` returns the state: `"waiting"`, `"approved"`, `"refused"`, `"lapsed"` or `"used"` |
| `limits.spent`, `limits.held`, `limits.left` | Per currency: what its payments count, what's running now, and what's left. `left` is `None` with your own decider, and with a policy engine, which keeps the counts |
| `PolicyBlocked` | A policy refused the payment before anything was sent ([How it works](#how-it-works)). `e.payment.receipt` is its receipt. `MandateViolation` is the user's mandate's refusal ([AP2 mandates](mandates.md)) |
| `ApprovalRequired` | A policy asked for a person's approval. `e.payment.receipt` is `pending` (`human_approval`) |
| `Decision(kind, reasons=(), *, policy_version=, policy_mode=, decision_id=, token=, policy_id=)` | A decider's answer. `kind` is a `VerdictKind`, or `"allow"`, `"deny"` or `"ask"`. `policy_mode` is a `PolicyMode`, `"local"` by default. `policy_id` is a policy service's own name for the policy it decided under |
| `DecisionRequest` | What a decider decides: the payment, and what the policy counts already |
| `provo.decided()` | While a payment runs: its verdict so far, and the intent and offer decided on, with the decision tokens a vault needs. `None` outside a block, or before anything is decided |
| `PolicyServiceError`, `EngineUnavailable`, `IntegrationError` (from `linkhash.provo`) | What a hosted service's client raises, each a `PolicyServiceError`. `EngineUnavailable` means the engine couldn't answer: ask again. A decider of your own may raise it too. `IntegrationError` means the setup is wrong; its `code` is the engine's |
| `linkhash.core.services`, for code that holds the instance itself | `Instance`, and its key in a `KeyFile` or a store of yours (`InstanceKeys`), as [the protocol](../specs/linkhash-service-protocol.md) defines them |
