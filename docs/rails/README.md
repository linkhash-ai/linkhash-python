# The rails

A rail is one way an agent can pay: x402, MPP, ACP, UCP or a card. This page covers what the five rails share:

- the block every payment runs in,
- how a rail is picked,
- what each receipt records about who paid whom,
- what each rail can do.

Each rail's own page has the rest: what to install for that rail alone, its config, its outcomes, and what to know.

Each rail's page shows where Provo fits into that rail. It also links the rail's own docs: its protocol, its SDK and its provider. Those docs are authoritative for the rail itself. The examples on these pages show one way to make the SDK's or the provider's calls around Provo's. Check them against those docs.

| Rail | What it is | Its page |
|---|---|---|
| x402 | HTTP 402 payments: the seller answers 402 with its price, and the agent pays it in a token, on-chain (EVM, Solana, TON) | [x402](x402.md) |
| MPP | The Machine Payments Protocol: the same 402 pattern, paid on Tempo | [MPP](mpp.md) |
| ACP | The Agentic Commerce Protocol: a merchant's checkout, paid with your payment provider's delegated token, or a Stripe shared payment token | [ACP](acp.md) |
| UCP | The Universal Commerce Protocol: a business's checkout, over REST or MCP | [UCP](ucp.md) |
| Cards | A virtual card the agent pays with, through Stripe Issuing or Lithic | [Cards](cards.md) |

[Every rail at once](../every-rail.md) puts all five in one chain.

## What every rail shares

- **One block, one payment.** Every payment runs in a `payment()` block, from `provo`: `with payment(agent_name=…, idempotency_key=…, prev_hash=…) as p:`. `pay()` opens one for you. It's the same block on every rail, so one chain can mix rails.
  - A second payment in the block isn't made. x402 aborts it, and its SDK raises its own `PaymentError`. MPP, ACP, UCP and cards raise `provo.OnePaymentPerBlock`.
  - Nothing is paid outside a block. Where no block is open, MPP, ACP and UCP raise `provo.NoPaymentBlock`, x402's SDK raises its own `PaymentError`, and a card raises `RuntimeError`. A worker thread doesn't inherit the block it was started in.
- **You keep the state.** Provo keeps nothing. Store each `p.receipt`, and pass its `receipt_hash` as the next block's `prev_hash` ([Managing your chain](../your-chain.md#managing-your-chain)).
- **Every attempt is a receipt.** Its status is one of these:
  - `settled`, `failed`, `cancelled` or `pending`;
  - `policy_blocked`, refused by your limits;
  - `settlement_unknown`, when money may have moved but nobody can say yet.

  A payment channel's deposit is `escrowed`, and what comes back from it is `released` ([Payment channels](../channels.md)).
- **Open receipts are closed later, never paid again.** The rail's `resolve(...)` closes a `settlement_unknown` or `pending` receipt. A payment channel's are closed by `resolve_channel()` (x402) or `resolve_session()` (MPP). It writes a new receipt that points at the open one, in `railDetail.resolvesReceiptId` ([Open receipts: closing them](../your-chain.md#open-receipts-closing-them)).
- **Your limits decide first, on every rail.** A policy decides each payment at the most it can charge, before anything is signed. A payment channel's deposit is the exception, on x402 and MPP: your client signs it first, and the policy decides it before it leaves for the seller. Through a vault that holds the keys, it is decided before it's signed ([Your own limits](../limits.md)).
  - The user's AP2 mandate decides only the UCP checkouts that carry it, after your policy ([AP2 mandates](../mandates.md)).
  - With no mandate to check, `payment(..., mandate_ref="…")` writes a reference into `intent.mandateRef` as given, unchecked.
- **Anyone can check the receipts.** `provo.verify(receipts, [public_key])` runs the core checks and every rail's own.
  - The rail checks are `X402Checks`, `MPPChecks`, `ACPChecks`, `UCPChecks` and `CardChecks`. Each comes from its rail's package: `linkhash.provo.rails.x402`, `…mpp`, `…acp`, `…ucp` and `…card`. To run only some, give them as `checks=[…]`, and `checks=()` runs none.
  - They need no rail's SDK, and neither does `provo verify`, with one exception. Checking a payment channel's vouchers needs `x402[evm]` for x402's, or `pympp[tempo]` for MPP's.

### Why a `payment()` block, and not `attach()` alone

`attach()` alone could write receipts for some rails. The block is what keeps them accurate on every rail, the same way:

- **Cards have no request to watch.** The merchant charges the card through the card network, outside your SDK, maybe days later. Only the block says where a card purchase starts and where it ends.
  - At the start, earlier charges are left out, and your policy is checked first.
  - At the end, its receipt is written.

  Guessing from the agent's SDK calls would pin a late capture on the wrong purchase. And `atexit` doesn't run when a container is stopped.
- **One key per payment, across retries.** POV, the outcome vocabulary receipts are written in, says a retry keeps its idempotency key while an earlier attempt may have settled. The block's `idempotency_key` is yours, so a retry keeps it, and `verify` catches a payment settled twice. The rails' own ids can't do this. x402's nonce exists only after signing, and an MPP challenge's id can repeat.
- **Your chain, without forks.** You pass `prev_hash`, so you link receipts in the order you choose ([Managing your chain](../your-chain.md#managing-your-chain)). If Provo kept your chain itself, two payments at once could link to the same receipt.
- **A refusal reaches your code as itself.** Your policy raises `PolicyBlocked`. The user's mandate, on a UCP checkout under AP2, raises `MandateViolation`. Neither arrives as a rail SDK's generic payment error.
- **The parts of one payment meet in the block.** A checkout has a total, a payment token and a `complete` call. The token often comes from another client, a tokenizer. Nothing is kept between payments.

So without `pay()`, adopting Provo is two changes:

1. `attach(…, policy=…)` once per client.
2. A block around each payment.

Everything else is the rail's own SDK, as you use it now. How `attach` watches an x402 client is on [x402's page](x402.md#how-attach-works).

## How a rail is picked

- **From a seller's 402: x402 or MPP.** `provo.pay(url, rails=…)` and `provo.quote(url, rails=…)` read the seller's 402. They use the first of your rails it names ([A seller that may speak x402 or MPP](mpp.md#a-seller-that-may-speak-x402-or-mpp)).
  - `rails=` is what `provo.setup()` returned, or a list of the clients you attached.
  - With async clients, use `await provo.apay(…)` and `await provo.aquote(…)`.
- **Checkouts and cards: by name.** ACP, UCP and cards don't answer with a 402, so name them in `options=`. Use `provo.acp(…)`, `provo.ucp(…)` or `provo.card(…)` ([Pay on any rail](../getting-started.md#pay-on-any-rail)). Given only such clients and no `options=`, `pay()` and `quote()` raise `TypeError`, naming the option to use.
- **Or found: `provo.discover(url, rails=…)`**, or `await provo.adiscover(…)`. It returns the rails that can pay the counterparty: those a 402 names in your order, else UCP first, then ACP and cards. Each is a `provo.RailOffer`, with `rail`, `client`, `evidence` and `detail`. Its `evidence` says how it knows:
  - `"402"`: the URL asks for payment, and its 402 names this rail (x402, MPP). Then only those count, since that resource sells itself.
  - `"profile"`: the business's UCP profile offers checkout over this client's transport, REST or MCP. The profile is `/.well-known/ucp` at the URL's origin. `detail` has its endpoint and payment handlers.
  - `"caller"`: ACP and cards publish nothing to check, so they're listed on your say, after the rails with evidence.

  It pays nothing and makes no receipt. On a checkout rail, the quote is the checkout itself. `provo.quote(url, rails=…, options=provo.ucp(cart=…))` opens and quotes one, and `provo.pay(q, rails=…, …)` pays that one ([ACP](acp.md), [UCP](ucp.md)).
- **Sync or async:** the client you attach decides. What each rail takes:

  | Rail | Sync client | Async client | Picked from a 402 by `provo.pay` / `quote` (sync) | Picked from a 402 by `provo.apay` / `aquote` (async) |
  |---|---|---|---|---|
  | x402 | `x402ClientSync`, paid through a `requests.Session` | `x402Client`, paid through an `httpx.AsyncClient` | yes | yes |
  | MPP | none: pympp is async only | an `httpx.AsyncClient` | no | yes |
  | ACP | `httpx.Client` | `httpx.AsyncClient` | no: no 402 | no: no 402 |
  | UCP | `httpx.Client` (REST) | `httpx.AsyncClient` (REST), an MCP session | no: no 402 | no: no 402 |
  | Cards | the issuer's SDK client (Stripe, Lithic) | none | no: no 402 | no: no 402 |

  The table is for clients you attach yourself. With rails from `provo.setup()`, `provo.pay()` pays every rail, in one list of options. A card is paid through its own sync client. Everything else is paid through the async clients, as `apay()` pays it, MPP too. `provo.quote()` prices MPP too. `apay()` and `aquote()` refuse a card with `TypeError`, before the seller is asked anything.

  What is awaited under `apay()`, so the event loop isn't held while it answers:
  - For an x402 or MPP charge, LinkHash's hosted policy engine, given by address. Its hosted vault too, for x402. Both are in early access ([join the waitlist](https://www.linkhash.ai/#join)). An MPP payment waits for the vault on the loop, except by its Stripe method.
  - For a UCP or ACP checkout through an async client, the policy engine too. It is awaited at the checkout's requests, its quote, its Stripe token step and the user's mandates (`await ucp.amandates()`).

  A card is sync. From asyncio, pay it with `await asyncio.to_thread(provo.pay, …)`. An MPP session's deposit that a vault signs or checks is decided inside the SDK's signer, on the loop ([In production](../production.md)).

## Asking the price first

Each rail's `quote()` returns a `provo.Quote` without paying ([Asking the price first: `quote()`](x402.md#asking-the-price-first-quote)):

- MPP: `await mpp.aquote(http, url)`.
- ACP: `acp.quote(http, session_id)`, and `aquote` for async clients.
- UCP: `ucp.quote(http, checkout_id)`, and `aquote` for async clients.
- Cards: a card can't ask a price, so `cards.quote()` is always `unsupported`.

A card's quote from `provo.quote(…, options=provo.card(…))` is `unsupported` too, but payable. `provo.pay(q, …)` pays it, with its card's limit as the ceiling ([Cards](cards.md)).

## Who paid whom, on each receipt

Every receipt names the payment's parties in its rail's `railDetail`. The common fields carry the amount, the counterparty and the reference.

| Rail | Who paid | Whom | With what |
|---|---|---|---|
| x402 | `payer` (the wallet that signed) | `payTo` | `asset`, `network`; the transaction is `railReference` |
| MPP | `payer` (from the credential's `source`, a `did:pkh`) | `recipient` | `currency`, `chainId`; `txHash` |
| ACP | the agent (its key signs the receipt) | `allowanceMerchantId` (also `offer.payTo`) | `paymentMethodType`, `paymentMethodBrand`, `paymentMethodLast4` (the display details you send, never the number) |
| UCP | the agent; for a crypto handler's signed x402 credential, `x402Payer` | `business`: the business's origin (also `offer.payTo`) | `instrumentType`, `instrumentBrand`, `instrumentLast4` (the instrument's display details); for a crypto credential, `x402Network`, `x402Asset`, `x402PayTo`, `x402AmountAtomic`, `x402Nonce`, `x402ValidBefore` (Permit2's deadline) and `x402TransferMethod` (`eip3009` or `permit2`) |
| Cards | `cardId`, `cardholder` (Stripe: the cardholder; Lithic: the card's account token), `last4` | `merchantName`, `merchantNetworkId`, `merchantCategory` | `issuer` (`stripe`, `lithic`) |

A receipt never holds a card number or a payment token. Beside the receipt's own signature and its decisions', it holds only two kinds of payment signature:

- a payment channel's vouchers (`voucherSignature`), so the rail's checks can verify each one;
- on Solana, the payer's own signature on the transaction (`payerSignature`), which `resolve()` uses to find it on the chain.

## Each vendor's checkout is its own session

An agent may open checkouts with several vendors at once, on different rails. Each session lives at its merchant, and Provo holds none of them. There is no cart or order spanning vendors, no list of open checkouts, and no canceling of the ones you abandon. Your receipt chain is what ties the purchases together afterward.

- **Open checkouts in parallel; pay one at a time per chain** ([Managing your chain](../your-chain.md#managing-your-chain)). Opening a checkout isn't paying, and makes no receipt.
- **The mandate isn't a session either.** `mandate()` checks each UCP checkout under AP2 against the user's limits, across vendors. It holds no checkouts. It counts what your receipts say was spent, and reserves amounts only while payments are running in that process.
- **Canceling is yours.** Close the checkouts you won't pay. Provo won't.

## What each rail can do

`provo.capabilities()`, or `capabilities("card")`, is a fixed table of what each rail's adapter supports. It lets you tell "this rail can't" from "not done yet". For each rail it says:

- whether it quotes and resolves;
- where `check_refunds` reads what came back: `"issuer"`, `"order"`, `"webhook"`, or none ([Money that came back: refunds and disputes](../your-chain.md#money-that-came-back-refunds-and-disputes));
- whether `check_on_chain` can confirm it;
- its clients, and how `discover` knows it;
- whether it hands the user's closed mandate to the merchant.

<!-- example:rails-capabilities -->
```python
from linkhash import provo

for rail, can in provo.capabilities().items():
    print(f"{rail:5} quote={can.quote} resolve={can.resolve} money_back={can.money_back} discovered_by={can.discovered_by}")
```
<!-- /example:rails-capabilities -->

It prints:

```text
x402  quote=True resolve=True money_back=None discovered_by=402
mpp   quote=True resolve=True money_back=None discovered_by=402
acp   quote=True resolve=True money_back=webhook discovered_by=caller
ucp   quote=True resolve=True money_back=order discovered_by=profile
card  quote=False resolve=True money_back=issuer discovered_by=caller
```

It needs no rail's SDK: it reads the adapters' own tables.
