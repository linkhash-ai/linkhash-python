# Provo Common Vocabulary

**Relationship**: POV ("one vocabulary for outcomes") defines how a payment *ends*; this document defines the nouns and verbs of the whole payment conversation, and the library's interfaces are named in its terms.

> Rule of the document: **interfaces are derived from the vocabulary, never the other way around.** If a method signature can't be expressed in these terms, either the signature is wrong or a term is missing.

---

## Part A — What the protocols say

Each protocol has its own nouns for the same six moments of a payment. Laying them side by side exposes the natural joints where a common model can cut:

| Moment | x402 | MPP | ACP (checkout) | AP2 | Cards (PSP model) |
|---|---|---|---|---|---|
| Who pays | payer / client | agent | buyer agent | user + agent | cardholder / agent |
| The ask | `PaymentRequirements` (in `accepts[]`) | `Challenge` (id, realm, method, intent, expires, digest) | `CheckoutSession` (line items, totals) | the checkout, signed by the merchant | (merchant's price — implicit) |
| The authority to spend | wallet signature (on EVM, EIP-3009 or Permit2; on Solana and TON, a signed transaction or message) | `Credential` (method proof) | delegated payment token (`SharedPaymentToken`) | open and closed payment and checkout mandates (signed) | card token, 3DS |
| The act of paying | `PAYMENT-SIGNATURE` + facilitator `/verify` + `/settle` | `Authorization: Payment` + verification | checkout state machine → `completed` | mandate exchange | auth → capture |
| The proof afterward | `PAYMENT-RESPONSE` (txHash) | `Payment-Receipt` (challengeId, reference) | order confirmation | — | charge record, statement |
| Paying repeatedly | `batch-settlement` (escrow + vouchers) | `session` (escrow, per-unit charges) | — | mandate renewal | stored credential |

Three conclusions the table forces:

1. **The six moments are universal** — every rail has an ask, an authority, an act, and an aftermath. The rails only differ in *what those objects are called and who holds them*.
2. **The ask and the intent are different objects** — a subtlety most wrappers flatten. The payer wants something; the seller asks for terms; payment happens only when they meet. Keeping them separate is what lets a policy engine evaluate a *price* before it commits.
3. **Retried payments are new acts of the same intent** — which is why outcome vocabularies (POV) need attempts, not just payments.

---

## Part B — The canonical model

Four planes. Every entity belongs to exactly one; interfaces read across planes but never merge them.

### B.1 The Intent plane — what the caller wants

| Term | Definition | Fields (normative) |
|---|---|---|
| **Intent** | The caller's goal: pay this party, at most this much, for this reason | `to`, `maxMoney`, `purpose` (on a receipt, its hash: `purposeHash`), `idempotencyKey`, and the user's mandate where one decided (`mandateRef`, `mandate`) |
| **Money** | A decimal amount + currency, never a float | `amount: string`, `currency: "ISO4217 or token symbol"` |
| **Principal** | The human or organization whose authority is being exercised | an opaque id (PRF §3.1) |
| **Agent** | The software holding delegated keys, acting for a Principal | `name`, `keyFingerprint`, `signer` (where its receipt key is held) |

### B.2 The Terms plane — what the counterparty asks

| Term | Definition | Fields (normative) |
|---|---|---|
| **Offer** | The counterparty's ask: what is available, at what price, on which rails, until when. Where the counterparty states none before it charges (a card at a merchant), the price the payer was given for it | `amount` (a `Money`), `rail`, `offerRef`, `expires`, `network`, `payTo` |
| **Rail** | A named execution channel (`x402`, `mpp`, `card`, `acp`, `ucp`) | a string id; what each can do is `capabilities()` (Part C) |
| **Counterparty** | Who gets paid / what resource is bought | `url`, `merchantId`, or `walletAddress`, plus `name` |

*Design rule: **policies are evaluated against Intent+Offer, never against Intent alone.*** A per-day cap can be checked on the intent; "don't pay more than $5" can only be checked when the offer's real price is known. This is why `quote()` exists (Part C).

*Design rule: **every Offer belongs to one Counterparty, and Provo never holds a session across them.*** An agent may deal with several vendors at once, on different rails, each with its own capabilities and terms. Each checkout, cart or session lives at its own counterparty, with its own id, totals and expiry. Provo has no session, cart or order spanning vendors. It doesn't track which checkouts are open, merge them, or cancel abandoned ones. What ties purchases together afterward is the receipt chain: one receipt per payment, each naming its own counterparty. Comparing vendors is one quote, and one Offer, per counterparty, and the choice is the caller's. A cross-vendor cart, if an agent needs one, belongs to the agent or to a layer above Provo. A Mandate isn't a session either: it limits spending across counterparties, and holds no checkouts.

### B.3 The Authority plane — who may, and who decided

| Term | Definition | Fields (normative) |
|---|---|---|
| **Policy** | A declarative set of limits (a cap per payment, a cap per day, a budget, a merchant allowlist), named and versioned, checked in the payer's process or by a policy service. Policies nest: a payment must satisfy every policy around it, innermost first. A policy's history is the payments it decided | `policyId` and `policyVersion` on every decision |
| **Verdict** | The answer to "may this intent+offer proceed?", combined from the decision of each policy that ran | `allow \| deny \| ask`, and its decisions (each: `decisionId`, `policyId`, `policyMode`, `policyVersion`, `reasons[]`, and a decision token: a policy service's on any decision, a local policy's on `allow`) |
| **Approval** | A human's answer to a Verdict of `ask` | none on a receipt: whoever asked records it. The payment that waits is `pending` · `human_approval`, naming the decision that asked (`outcome.decisionId`); paid once approved, it is decided again |
| **Mandate** | The user's standing, signed authorization, carried with the payment (an AP2 mandate) | `mandateRef` on the Intent, and the mandate itself, as signed, in `mandate` (PRF §3.7) |
| **Credential** | The proof actually presented to the rail to execute | internal to the rail's client; a receipt never carries it, but for a payment channel's voucher (`railDetail.voucherSignature`), which claims from that channel's escrow alone, and, on Solana, the payer's signature on the transaction, which pays nothing by itself |

*Design rule: the Verdict is an artifact.* Every decision behind a paid, blocked, or asked-about payment has a `decisionId`, minted by whoever decided (the policy service, or the library for local policies); if no policy ran, the receipt's verdict is `null`, so "no decision" is itself provable.

### B.4 The Evidence plane — what can be proven afterward

| Term | Definition | Fields (normative) |
|---|---|---|
| **Attempt** | One execution try of an Intent against one Offer | `attemptNo`, `rail`, `timestamps` |
| **Outcome** | What happened to an Attempt, in POV terms | POV object: `status`, `stage`, `finalityClass`, `error`, `retryAction`… |
| **Receipt** | The signed, hash-chained evidence of an Attempt | (PRF §3): embeds Intent + Offer + Verdict + Outcome, `railReference`, `prevReceiptHash`, `signature` |
| **Ledger** | The append-only chain of receipts | kept by the caller; `verify()` proves its integrity |

The full sentence the four planes speak:

> **Intent** (I want) meets **Offer** (you ask) under **Policy** (we allow) producing a **Verdict** (decision) → an **Attempt** (the act) with an **Outcome** (in POV words) preserved as a **Receipt** (the proof) in the **Ledger** (the memory).

### B.5 Mapping the protocols onto it

| Protocol object | Canonical term |
|---|---|
| x402 `accepts[]` / `PaymentRequirements` | **Offer** (`rail: "x402"`, `expires` from `maxTimeoutSeconds`) |
| x402 `PaymentPayload` (the signed authorization: EIP-3009 or Permit2 on EVM, a signed transaction or message on Solana and TON) | **Credential**; it goes to the seller, never onto a receipt, but for a channel's voucher and, on Solana, the payer's signature (B.3) |
| x402 facilitator `/verify` → `isValid: false` | Outcome: `failed` at stage `validate` |
| x402 facilitator `/settle` `transaction` | Outcome `settled`; Receipt `railReference` |
| MPP `Challenge` | **Offer** (`expires`, `offerRef: challenge.id`) |
| MPP `Credential` | **Credential** |
| MPP `Payment-Receipt` | **Outcome** (`settled`) + `railReference` |
| MPP `session`, x402 batch-settlement channel | A payment channel. Its deposit's receipt (`escrowed`) is its record, its channel id (`railDetail.channelId`) its reference; its requests, settlements and releases are POV §5.5's outcomes |
| ACP `CheckoutSession`, a UCP checkout | **Offer**: the session's total once it's ready to pay; `offerRef` names the session (Part C) |
| An AP2 mandate (the user's open mandate, and a payment's closed mandate) | **Mandate** (`mandateRef`, and the presentation itself in `mandate`: PRF §3.7) |
| Card authorization / capture | Outcome stages `authorize` / `settle`; `finalityClass: reversible_window` |

---

## Part C — The interface

The library's functions are named in these terms. In Python, from `linkhash.provo`:

| Function | What it does |
|---|---|
| `pay(to, rails=…, idempotency_key=…, prev_hash=…)`, `apay(…)` | Intent → Verdict → Attempt → Receipt: pays, and returns the payment with every receipt the call made |
| `quote(to, rails=…)`, `aquote(…)` | Asks without paying: the Offer, and the Verdict on it (below) |
| `discover(url, rails=…)`, `adiscover(…)` | Which rails can pay a counterparty, each with its evidence. Pays nothing |
| `verify(receipts, public_keys, …)` | The Ledger's integrity: hashes, signatures and links (PRF §2) |
| `capabilities(rail=None)` | What each Rail can do in the library: quote, resolve, read what came back, be checked on chain |
| `setup(config, policy=…)` | Sets the rails up from a config ([`provo-config.schema.json`](provo-config.schema.json)); what it returns has `list_rails()` (each rail, `configured` or `unconfigured`) and `resolve(receipt, prev_hash=…)` |
| `policy(…)` | Makes a Policy: its id and its limits |
| `check_refunds(receipts, …)` | Reads, by `railReference`, what came back on settled payments. Makes no receipt (POV §5.3) |

The library keeps no receipts: the caller keeps the Ledger, and gives each payment the hash of its newest receipt.

### `quote()` results

A quote never answers with a bare `null`. "No offer" has several causes, each needing something different from the caller, so every result says which one it is:

```jsonc
{
  "status":  "offered | free | unsupported | unavailable",
  "rail":    "x402",
  "offer":   { … },      // the Offer: always on offered; on unsupported, when there was one; else null
  "verdict": { … },      // the Verdict, on offered only; null when no policy ran
  "error":   { … },      // POV's error object: always on unsupported and unavailable; else null
  "checkout": "…",       // on ACP and UCP only: the checkout this quote opened or read
  "alternatives": [ … ]  // when several options were quoted: every other option's quote
}
```

| `status` | When | `error` (POV §7) | What the caller does |
|---|---|---|---|
| `offered` | The counterparty named terms this client can pay: an x402 or MPP 402, an ACP or UCP checkout's total when it's ready to pay | — | Decide on the offer and verdict; `pay()` with it |
| `free` | The counterparty answered without asking for payment (x402, MPP: a `2xx` or `3xx`) | — | Nothing to pay |
| `unsupported` | This client can't pay through it: the rail has no way to ask a price (cards, known before any network call); or the terms are ones this client can't pay (no scheme for the seller's network; a token whose decimals aren't known; a price that can't be read); or the rail isn't set up here. The offer, when there was one, is kept for the record | `unsupported_capability` (`change_rail`), `validation_failed` (`fix_request`), `rail_not_configured` (`fix_configuration`) | Try another rail, or set the client up for it |
| `unavailable` | No usable offer now: the counterparty couldn't be reached, timed out (`timeout` from a checkout or a rail's own quote, `rail_unavailable` from `quote()` of a URL), or refused (an HTTP `4xx`); or a checkout is closed (completed, canceled, expired) or not ready to pay (missing details, no total yet) | `rail_unavailable`, `timeout`, `counterparty_rejected`, `validation_failed` | By the code's retry action: quote again later, open a new checkout, or complete the one you have |

Rules:

1. **Errors are POV's codes** (`OutcomeError` is POV's `error` object: `code`, `retryable`, `retryAction`, `message`), so a quote fails in the same terms as a payment.
2. **The verdict needs the offer.** Policies are evaluated against an offer (B.2's rule), so only an `offered` quote has a verdict; on any other it is `null`. On an offer, the verdict is whatever ran: the agent's policies, the rail's own controls (x402's spend controls, an MPP method's limits) and the user's mandate, with each one's reasons; `null` when none did.
3. **Misuse raises; outcomes return.** Bad arguments raise an error, because they're the caller's bug, and so does `pay()` with an option whose rail isn't set up. Everything in the table above is a normal result and returns.
4. **A quote makes no receipt.** Nothing was attempted. A payment refused after a quote gets its receipt from `pay()`.
5. **Every rail returns the same shape.** Each rail's own `quote()` answers `offered`, `free`, `unsupported` or `unavailable`. A rail that can't ask a price says so in `capabilities(rail).quote` (cards), and its quote is `unsupported` before any network call.
6. **On ACP and UCP, a quote is an open checkout** (below).
7. **A quote checks; it never holds.** Checking an offer against a mandate reserves nothing and counts nothing, so quoting again and again spends no budget. `pay()` checks again, at the rail's signed maximum, because the price may have moved since the quote.

#### On checkout rails, the quote is the checkout

On x402 and MPP, asking the price leaves nothing behind. The request goes unpaid, the 402 names the price, and paying sends the same request again, signed.

ACP and UCP have no call that only asks a price. A catalog or search result lists prices, and that's what a user chooses from, but a listed price isn't an offer: it has no expiry, no tax or shipping, and binds nobody. The real total, with tax, shipping and discounts, exists only on a checkout session. The agent creates one with the items, and the merchant answers with a live session: an id, a status, the totals and an expiry. Paying means completing that session. So on these rails a quote opens a checkout, and that checkout is what gets paid:

- **The offer is that session.** Its `offerRef` is the session's id.
- **`pay()` completes the same session, never a new one.** A new session is priced again: a fare can rise, a discount can lapse, stock can run out. So the agent would pay a price nobody quoted or approved. Under UCP's AP2 extension, the user's mandates are also bound to the signed checkout's hash, so they don't fit another session.
- **`pay()` reads the session again before completing it.** Its total may have changed since the quote (the session expired, or a price moved). The current total is what policy checks. If it is higher than the quoted offer, or in another currency, `pay()` refuses, and the caller quotes again. A lower total is paid as it is.
- **An unpaid quote is canceled, or left to expire.** Both protocols have a cancel call, and a merchant may hold stock for an open session. Canceling a quote makes no receipt; nothing was attempted.

---

## Part D — Worked examples

### Example 1 — pay for an API call, happy path

```python
from linkhash import provo

# receipts: what you kept so far, which a cap per day counts
limits = provo.policy(policy_id="briefings", max_per_day={"USDC": "40.00"}, receipts=receipts)
rails = provo.setup("provo.json", policy=limits)
p = provo.pay(
    "https://api.marketdata.example/company/AcmeCorp",
    rails=rails,
    idempotency_key="briefing-2026-10-19",
    prev_hash=last_hash,  # your newest receipt's hash; None starts a chain
    purpose="daily briefing: Acme filings",
)
```

The seller's 402 names its terms (`accepts[]`): the **Offer**, 0.08 USDC on x402, good for 60 s. The local policy passes: the **Verdict** is `allow` (`policyMode: local`). The x402 client signs an EIP-3009 authorization (the **Credential**), the facilitator settles, and the **Outcome** is `settled`, `irreversible`. The Receipt, in part:

```json
{
  "receiptId": "rcpt_01a154784e2f…",
  "intent":   { "to": {"url": "…/AcmeCorp"}, "maxMoney": {"amount": "0.08", "currency": "USDC"}, "purposeHash": "sha256:5f21…" },
  "offer":    { "amount": {"amount": "0.08", "currency": "USDC"}, "rail": "x402", "offerRef": "…", "expires": "…" },
  "verdict":  { "kind": "allow", "decisions": [ { "kind": "allow", "decisionId": "dec_01a1547846e9…", "policyId": "briefings",
                                                   "policyMode": "local", "policyVersion": 1, "reasons": [],
                                                   "decisionToken": "eyJhbGciOiJFZERTQSJ9.…" } ] },
  "attempt":  { "attemptNo": 1, "rail": "x402" },
  "outcome":  { "status": "settled", "stage": "settle", "finalityClass": "irreversible" },
  "amountSettled": { "amount": "0.08", "currency": "USDC" },
  "railReference": "0x7f3a…9c1b",
  "prevReceiptHash": "sha256:81aa…", "signature": "ed25519:4a8b…"
}
```

### Example 2 — local cap blocks the payment (no rail is touched)

Cap: `max_per_day` is 40.00 USDC; the payments this policy decided today already total 39.95 USDC. A new 0.08-USDC intent arrives:

```json
{
  "verdict": { "kind": "deny",
               "decisions": [ { "kind": "deny", "decisionId": "dec_01a154b0c2a7…", "policyId": "briefings", "policyMode": "local",
                                "policyVersion": 1, "reasons": ["daily_cap", "remaining:0.05"], "decisionToken": null } ] },
  "outcome": { "status": "policy_blocked", "stage": "validate", "finalityClass": "none", "decisionId": "dec_01a154b0c2a7…",
               "error": { "code": "policy_denied", "retryable": false, "retryAction": "escalate_human" } }
}
```

No rail was contacted, and the refusal is a signed receipt: the record that the policy said no.

### Example 3 — the reply is lost mid-payment

Facilitator broadcast succeeded; the `/settle` reply never arrived:

```json
{
  "outcome": { "status": "settlement_unknown", "stage": "submit",
               "error": { "code": "rail_unavailable", "retryable": false, "retryAction": "reconcile_first" },
               "reconcileBy": "2026-10-19T14:10:00Z" },
  "railReference": null
}
```

The receipt stays as written. `rails.resolve(receipt, prev_hash=…)` asks the rail what happened and never pays again; once the rail answers, a *new* receipt records `settled` and points at the unknown one (`railDetail.resolvesReceiptId`, PRF §3.3). The unknown one is never edited, and the chain stays intact. Until then the caller starts no attempt under a new idempotency key (POV §8.1).

### Example 4 — `quote()` before paying

Under a policy with a merchant allowlist that doesn't name this seller:

```python
q = provo.quote("https://api.data.example/pro", rails=rails)
# q.status   "offered"
# q.offer    {"amount": {"amount": "1", "currency": "USDC"}, "rail": "x402", "expires": …, …}
# q.verdict  deny, its decision's reasons: ["merchant_not_in_allowlist"]
```

Nothing was paid or held, and no receipt was made. A card quoted the same way answers `unsupported` (`error.code`: `unsupported_capability`, `retryAction`: `change_rail`), with a `null` verdict: a card can't ask a price, and `pay()` checks the card's limit before it's used.

---

## Part E — Normative rules for the vocabulary itself

1. New terms enter only with: definition, owning plane, one-line "what existed before this term" rationale.
2. Verbs are fixed for major versions: `pay`, `quote`, `discover`, `verify`, `capabilities`, `list_rails`.
3. A term graduates from a single-rail detail to the canonical model only when a second rail needs it.
4. Nothing in the Evidence plane is ever deletable — `cancelled` and `failed` are receipts too.
5. POV is the only authority for Outcome content; cross-reference, never restate.
