# Payment Outcome Vocabulary (POV) — 1.0

**Status**: 1.0
**Audience**: payment-rail implementers, agent-framework authors, PSPs, facilitators, auditors

> One vocabulary for *what happened to a payment*, regardless of which rail carried it.

---

## 0. In one minute

Every payment outcome, on every rail, answers the same three questions:

| Question | Field | Possible answers |
|---|---|---|
| **What happened?** | `status` | `settled` · `failed` · `policy_blocked` · `cancelled` · `pending` · `settlement_unknown` · `escrowed` · `released` |
| **How far did it get?** | `stage` | `validate` → `authorize` → `submit` → `settle` |
| **Could money have moved?** | implied by `stage` | Before `authorize`: **never**. From `submit` onward: **maybe, even on error** |

If the status is `failed`, a fourth question — **why?** — is answered by `error.code`, and a fifth — **what should I do?** — by `error.retryAction`.

If the status is `settled`, one more question — **is it really final?** — is answered by `finalityClass`, because a settled card charge (reversible for weeks) and a settled USDC transfer (final in seconds) are not the same promise.

A complete outcome, as an agent would see it after paying for an API call over x402:

```json
{
  "status": "settled",
  "stage": "settle",
  "finalityClass": "irreversible",
  "amountSettled": { "amount": "0.08", "currency": "USDC" },
  "railReference": "0x7f3a…9c1b",
  "railDetail": { "rail": "x402", "network": "eip155:8453", "scheme": "exact" }
}
```

And the same shape for a card payment that the bank declined:

```json
{
  "status": "failed",
  "stage": "authorize",
  "finalityClass": "none",
  "error": {
    "code": "insufficient_funds",
    "retryable": false,
    "retryAction": "escalate_human",
    "message": "Card declined: insufficient funds"
  },
  "railDetail": { "rail": "card", "nativeCode": "insufficient_funds" }
}
```

Two rails, two mechanisms, one shape. That is the entire point.

## 1. Why this exists

An agent paying over x402, MPP, a card, or a bank rail gets the answer to one question — *did the money move?* — in at least five incompatible dialects:

- **x402** returns `isValid` / `invalidReason` from a `/verify` call and `success` / `errorReason` from a separate `/settle` call;
- **MPP** speaks in HTTP status codes (402 = "pay or fix and retry", 403 = "stop, this is final") plus named problem types such as `payment-insufficient` or `verification-failed`;
- **card processors** expose object lifecycles (`requires_action → processing → succeeded`) with dozens of decline codes;
- **bank rails** return scheme codes (ACH `R01`–`R85`);
- and some rails cannot answer at all right away — the answer arrives later, in a webhook or on-chain.

Worse, the same word means different things in different places. "Insufficient funds" before any money moved is a fixable configuration problem. "Insufficient funds" reported after a transaction was broadcast might mean money is in flight. A naive retry in the second case **pays the merchant twice**.

POV defines a small, closed set of terms that can express all of these outcomes without losing information and without guessing. Rail-specific detail still travels — in an informational `railDetail` field — but nothing a program *decides on* lives there.

## 2. Glossary (plain English)

| Term | Meaning here |
|---|---|
| **Rail** | A system that moves value: x402 on Base, MPP via Stripe, a card network, ACH |
| **Outcome** | The record of what happened to one payment attempt |
| **Challenge** | A rail's "pay me first" message (HTTP 402 in x402 and MPP) |
| **Credential / payload** | The signed proof of payment the payer sends back |
| **Facilitator** | In x402, the service that verifies signatures and broadcasts to the chain on the seller's behalf |
| **Finality** | The point after which the rail will not undo the transfer |
| **Idempotency key** | A unique ID for one logical payment; sending it twice must not pay twice |
| **Reconcile** | Ask the rail what actually happened to a payment whose result we didn't receive |
| **Terminal** | An outcome that will not change (as opposed to one still in progress) |

## 3. Design rules

1. **Status says *what*; code says *why*.** A status is never also an error code.
2. **Same meaning, same word.** If two rails express the same thing, they map to the same term — `payment-insufficient` (MPP), `R01` (ACH), and `insufficient_funds` (card) are all `insufficient_funds`.
3. **Unknown is a real answer.** An outcome we cannot verify is reported as `settlement_unknown`, never rounded to `settled` or `failed`.
4. **Every error carries its stage,** because the same error is safe to retry before money moves and dangerous after.
5. **Every error says what to do next.** `retryAction` is part of the vocabulary, not left to convention. (MPP's split between a retryable 402 and a terminal 403 is the precedent.)
6. **"Done" is a class, not a boolean.** `finalityClass` carries the recourse the payer still has.
7. **Closed and append-only.** Terms are added through public review; they are never renamed or quietly redefined within a major version.

## 4. Stages — how far did it get?

```
                            ┌─────────── money may have moved ───────────┐
                            │                                            │
  validate ──▶ authorize ──▶ submit ──▶ settle
  │            │             │          │
  │            │             │          └─ rail reported a final result
  │            │             └─ handed to the network; result may be in flight
  │            └─ authority & funds confirmed; nothing irreversible yet
  └─ format, capability, and policy checks; nothing can move
```

| Stage | Meaning | What it looks like on real rails |
|---|---|---|
| `validate` | Local checks: request shape, rail capability, policy. **No money can move.** | capability pre-flight; policy verdict; x402 `/verify` returning `isValid:false`; MPP `malformed-credential` |
| `authorize` | The rail or counterparty confirmed authority and funds, but nothing irreversible has happened | x402 `/verify` returning `isValid:true`; a card authorization; an MPP credential accepted; a presented AP2 mandate |
| `submit` | The payment has been handed to the network. **From here on, money may have moved even if we got an error.** | transaction broadcast to Base; charge submitted to the card network |
| `settle` | The network reported a final result (per its own finality rules) | x402 `/settle` response; card `succeeded`; on-chain confirmation depth reached |

Every outcome carries `stage`: the stage reached (on success) or the stage where it stopped (on error). The boundary between `authorize` and `submit` is the single most important line in this document — it is the line between "safe to retry" and "reconcile first".

## 5. Status — what happened?

Eight values. Six are terminal (will not change); two are in progress. `status` alone says what happened: no other field changes its meaning (§5.4).

| Status | Terminal? | Meaning | Must also carry |
|---|---|---|---|
| `settled` | yes | Value transferred; final per the rail's finality rules | `finalityClass`, `railReference`, `amountSettled` |
| `failed` | yes | The rail or counterparty definitively refused | `error` |
| `policy_blocked` | yes | Refused by policy before the rail was ever contacted (always `stage: validate`) | `decisionId`, `error` |
| `cancelled` | yes | Caller aborted before submission | — |
| `escrowed` | yes | Value moved into escrow, held for a counterparty: a payment channel's deposit (§5.5) | `finalityClass`, `railReference`, `amountSettled` |
| `released` | yes | Value back from escrow to the payer: what a payment channel didn't use (§5.5) | `finalityClass`, `railReference`, `amountSettled` |
| `pending` | no | Waiting — see `pendingReason` for what it is waiting *on* | `pendingReason`, `expiresAt` |
| `settlement_unknown` | no → resolves | Handed to the network, result not verifiable yet. **Never auto-retry.** | `reconcileBy`, and `error.code` giving the *cause* (`timeout` or `rail_unavailable`) |

### 5.1 `pendingReason` — what is it waiting on?

| Reason | Who must act | Example |
|---|---|---|
| `human_approval` | a person in the payer's organization | the payer's own policy returned "ask a human", before anything was signed |
| `payer_action` | the payer (agent or user) | 3-D Secure challenge; fresh MPP/x402 challenge to be paid; mandate must be re-signed |
| `counterparty` | the merchant / seller | price being negotiated; order awaiting confirmation, or the merchant's approval |
| `network` | nobody — time | transaction broadcast, confirmations accumulating; card `processing` |

A `pending` outcome with `payer_action` carries `actionDescriptor` (what to do) and `expiresAt`. A `pending` with `network` carries `finalityClass: conditional` and the current confirmation evidence in `railDetail`.

*In the library*: `pending` · `network` arises in one place, the one where a rail the library supports says a payment was sent and isn't confirmed yet: x402's facilitator answering a settle with `success: false`, `errorReason: settlement_pending` and the transaction it broadcast (x402's own word for "broadcast, but its receipt wasn't seen"; §10.1). Its receipt is at stage `submit`, `finalityClass: conditional`, the transaction its `railReference`, and the facilitator's `errorReason` in `railDetail`, the evidence it has; x402's `resolve()` reads the chain and settles or fails it. Nowhere else does a rail report that state to the payer: x402's other answers are final or unknown; MPP's server answers once it has settled, and its sessions' steps are §5.5's; the checkouts (UCP, ACP) report the business's own states (`complete_in_progress`, and ACP's `pending_approval`, are `pending` · `counterparty`, and a completed checkout is settled at the handler's finality, `conditional` among them when the caller says so, `ucp.attach(finality=…)`); a card's issuer reports an authorization or its capture, which is `pending` · `counterparty` until the merchant captures (§10.3's `requires_capture`), and has no `processing` state for the payer. A batch-settlement deposit named `settlement_pending` stays `settlement_unknown`: its channel's receipts are resolved from the escrow's events (§5.5). `payer_action` arises on the checkouts (3-D Secure, an escalation) and on MPP, for a fresh challenge to pay (§10.2): `actionDescriptor` `{"type": "challenge", "url": …, "challengeId": …}` and `expiresAt` from that challenge.

### 5.2 Guarantees

- `settled` means final **per that rail**, not universally irreversible — read `finalityClass`.
- `settlement_unknown` must name a `reconcileBy` time and must resolve, through the rail's own recovery path, to a terminal status before any new attempt with a new idempotency key.
- `policy_blocked` without a `decisionId` is a bug, not an outcome.
- An `escrowed` outcome is never changed: what follows it are its channel's `settled` and `released` outcomes, which together never exceed what was escrowed (§5.5).

### 5.3 Money that comes back is outside the vocabulary

POV describes what happened to a payment the payer's library made: an attempt and its result. What happens to a settled payment later, without the payer's library doing anything, is not an outcome here:

- a **refund**, which the counterparty makes through its own processor;
- a **chargeback** or **dispute**, which a card network decides between the issuer and the merchant (and a **provisional credit**, or its reversal, that an issuer grants while one is open);
- a **return** (an ACH return, say), which the payer's bank makes.

None of these goes through the payer's library, so none gets an outcome or a receipt: the record is what was paid, and it doesn't change when money comes back. An implementation may look them up, read-only, by the payment's own `railReference`, through what the rail exposes (a card issuer's refunds and disputes; an order's adjustments on a checkout protocol), and use what it finds in its own checks (a spending limit that money back would otherwise appear to exceed).

A payment channel's unused deposit coming back is different: it was the payer's own money, held in escrow by a channel the payer opened and closes, so it is an outcome, `released` (§5.5).

### 5.4 One field says what happened

A reader knows what happened from `status` alone. Other fields say why (`error`), how far (`stage`), how much (`amountSettled`), how final (`finalityClass`) or how to link receipts (`railDetail`), but never change what `status` means. A new kind of event needs its own status, or is out of the vocabulary (§5.3); it is never an existing status at another stage.

### 5.5 Payment channels

A payment channel (an MPP session, an x402 batch-settlement channel) locks a deposit in escrow, pays each request with a signed voucher that raises what the counterparty may claim, and settles from escrow, one settlement covering many vouchers; what the channel didn't use goes back to the payer. Each money movement has its own outcome:

| Movement | Outcome |
|---|---|
| A deposit, into escrow (the opening one, each top-up) | `escrowed`: the money has left the payer's wallet, held for the counterparty |
| A paid request (its voucher accepted) | `pending` · `counterparty`: promised, not yet moved; the counterparty settles it later, or the payer takes it back once the channel closes |
| A settlement, escrow to the counterparty | `settled`, resolving the requests its running total covers |
| What the channel didn't use, back to the payer | `released`, resolving the requests no settlement covered |

At any time, what the channel holds is its deposits less its settlements and releases, zero once it has closed. What was spent is the settlements, as on every rail.

## 6. Finality class — is it really final?

Required on `settled`, `escrowed` and `released`; informative on `pending`.

| Class | Meaning | Examples |
|---|---|---|
| `irreversible` | No recourse after this point | confirmed USDC transfer (x402, MPP/Tempo); Lightning settled |
| `reversible_window` | Final now, but reversible under scheme rules for a period | card charges (chargeback window); ACH returns (2 banking days) |
| `conditional` | Finality still strengthening | on-chain, below the confirmation threshold; card `processing` |
| `none` | No value moved, or none established yet | every `validate`-stage outcome; `settlement_unknown`, where whether it moved isn't known (§5) |

Routing or automation **must not** move a payment from a `reversible_window` rail to an `irreversible` one without explicit permission — that silently removes the payer's recourse.

## 7. Error codes — why did it fail?

Each code has a one-sentence definition, the stages where it can occur, and what to do about it. Codes are grouped by **who can fix it**.

### 7.1 The caller can fix it

| Code | Definition | Stages | Do this |
|---|---|---|---|
| `validation_failed` | The request itself was malformed or inconsistent (bad amount, mismatched rail parameters) | validate | `fix_request` |
| `unsupported_capability` | The chosen rail cannot do what was asked — known from the capability matrix before any network call | validate | `change_rail` |
| `rail_not_configured` | The adapter exists but has no credentials or settings | validate | `fix_configuration` |
| `credential_invalid` | The payment proof was rejected as malformed, mis-signed, or replayed | validate, authorize | `fix_configuration` |
| `credential_expired` | The challenge, authorization, or mandate is past its validity | validate, authorize | `request_new_challenge` |
| `price_exceeded` | The counterparty's price is above the caller's ceiling (`maxMoney`) | validate, authorize | `raise_ceiling_or_abort` |

*In the library*: a payment's own ceiling is the most that one payment may cost, given for it alone: `pay(q)` pays a quote with its quoted price as the ceiling, and on x402 the amount signed is the ceiling a fresh 402 is read against. A price above it is `failed` · `price_exceeded` · stage `authorize`, before any policy decides (`PriceExceeded` is raised, a `PolicyBlocked`; the receipt's verdict holds no decision). A price within it that a policy refuses is the policy's: `policy_blocked`. A rail's cap per payment set once for every payment (the config's `max_amount_per_payment`, the x402 SDK's and pympp's caps) is the payer's policy, not a payment's own ceiling: `policy_blocked` (§10.1).

### 7.2 Policy decided

| Code | Definition | Stages | Do this |
|---|---|---|---|
| `policy_denied` | A spend rule refused the payment | validate | `escalate_human` |
| `policy_unavailable` | The policy service could not be reached and the configured failure mode is "closed" | validate | `retry_later` |

(An "ask a human" verdict is **not** an error — it is `status: pending`, `pendingReason: human_approval`.)

### 7.3 The counterparty or the money

| Code | Definition | Stages | Do this |
|---|---|---|---|
| `counterparty_rejected` | The merchant, facilitator, or issuer refused for a reason that is theirs (terms changed, merchant rule, generic decline) | authorize, settle | `escalate_human` |
| `insufficient_funds` | The payer's wallet, card, or account lacks the funds | authorize, settle | `escalate_human` |
| `limit_exceeded` | A rail-imposed velocity or amount cap was hit (distinct from the payer's own policy) | authorize | `retry_after_window` |

### 7.4 Infrastructure and time

| Code | Definition | Stages | Do this |
|---|---|---|---|
| `rail_unavailable` | The facilitator, processor, or network returned an error or could not be reached | validate, authorize | `retry_same_key` |
| `timeout` | No answer within the deadline | validate, authorize | `retry_same_key` |
| `rail_unavailable` / `timeout` **at `submit` or later** | Same causes — but now the money may have moved | submit, settle | **status becomes `settlement_unknown`**; `reconcile_first` |

That last row is the whole reason stages exist: the same two codes are harmless before submission and dangerous after it.

## 8. Retry actions — what should I do?

The closed set of values `error.retryAction` may hold:

| Action | Meaning |
|---|---|
| `retry_same_key` | Safe to retry immediately (with backoff) using the **same** idempotency key — nothing could have moved |
| `retry_after_window` | Safe to retry after the rail's stated window, same key |
| `retry_later` | Transient; retry after a pause, same key |
| `request_new_challenge` | Ask the counterparty for a fresh challenge / authorization / mandate; never reuse the old one |
| `fix_request` / `fix_configuration` | A human or deploy must change something before any retry makes sense |
| `change_rail` | This rail cannot do it; another might |
| `raise_ceiling_or_abort` | The price is higher than allowed; a human decides |
| `escalate_human` | Not retryable by software |
| `reconcile_first` | **Do not retry.** Query the rail for the true outcome, then decide |

### 8.1 The two rules that prevent double payment

1. **Never start a new attempt with a new idempotency key while a previous attempt is `settlement_unknown`.** Resolve it first.
2. **Only retry automatically in stages where nothing could have moved** (`validate`, `authorize`). This mirrors x402's rule that a facilitator may fail over on settlement *only if non-delivery is provable*, and MPP's rule that retryable problems return a fresh 402 while terminal ones return 403.

If an adapter cannot determine retryability, it must emit `retryable: false, retryAction: "reconcile_first"`. Caution is the default.

## 9. Decision tree for callers

```
received outcome
├── status = settled ─────────────▶ done. check finalityClass before assuming no recourse
├── status = failed
│     ├── stage ≤ authorize ──────▶ follow error.retryAction (safe: nothing moved, but MPP's push mode: below)
│     └── stage ≥ submit ─────────▶ the rail refused before broadcasting (e.g. x402 /settle success:false, §10.1): nothing moved; follow error.retryAction. If the rail can't confirm that, it isn't failed but settlement_unknown
├── status = policy_blocked ──────▶ read decisionId; the rule, not the rail, said no
├── status = cancelled ───────────▶ nothing happened
├── status = pending
│     ├── human_approval ─────────▶ wait for the approval webhook / poll
│     ├── payer_action ───────────▶ perform actionDescriptor before expiresAt
│     ├── counterparty ───────────▶ poll; may become failed or settled
│     └── network ────────────────▶ poll; finality strengthens over time
└── status = settlement_unknown ──▶ reconcile via the rail before reconcileBy. NEVER pay again first.
```

**One exception: MPP's push mode.** A push-mode credential is the hash of a transfer the payer already broadcast, and it succeeded, so a server's refusal after it (any `4xx`) comes after the value moved. Its outcome is `failed` · `credential_invalid` at `authorize` (§10.2), with `railDetail.mode: push` and the transfer in `railDetail.txHash`. Nothing was bought and the server has the value: its `retryAction` is `fix_configuration` (never pay again for it), and limits count it as spent, at the offer's amount, as they count `settled`. Read `railDetail.mode` on an MPP receipt before taking `failed` for nothing moved.

## 10. Mapping tables — how each rail's words translate

Adapters **must** translate per these tables. If a rail value has no row here, the default is `failed` / `counterparty_rejected` with the native value in `railDetail`, and the gap must be filed against the registry. That default is for what a rail or counterparty says. An error message on a checkout (UCP, ACP) that the adapter has no mapping for is `failed` · `validation_failed` · stage `validate`: the checkout wasn't completed. The payer's own SDK refusing before anything is created, in words no row names, is `failed` · `validation_failed` · stage `validate`: nothing was sent, and nobody else refused.

Another exception: a status the rail reports after the payment was sent (a checkout's status after complete, say) that the rail's own spec doesn't define. It can't say nothing moved, so its default is `settlement_unknown` · cause `rail_unavailable`, resolved by asking the rail again (§8.1: caution is the default).

### 10.1 x402

| Rail event | POV outcome |
|---|---|
| Initial `402` with `PAYMENT-REQUIRED` | not an outcome — the normal start of the flow; the adapter proceeds to pay |
| The payer's own x402 client refuses before signing (its built-in spend controls, or a payment policy registered on it) | `policy_blocked` · `policy_denied` · stage `validate` · the verdict records the control's decision (PRF §3.5); nothing was signed |
| The payer's x402 client has no scheme for the offered network, or can't do the payment flow | `failed` · `unsupported_capability` · stage `validate` |
| `402` returned **after** a payment payload was sent | `failed` · `price_exceeded` · stage `authorize` (§7.1) if the price it quotes now is over `maxMoney`, what was signed; else by the seller's error, as `/settle`'s reasons are read: a short balance `insufficient_funds`, an authorization run out `credential_expired`, a transaction whose simulation failed `insufficient_funds` when the payer's balance is known to be short, else `counterparty_rejected` (stage `authorize`); otherwise `credential_invalid` · stage `validate`, and always for a `batch-settlement` step |
| `/verify` → `isValid: false` | `failed` · `credential_invalid` · stage `validate` (`invalidReason` → `railDetail`) |
| `/verify` → `isValid: true` | internal transition to stage `authorize`; no outcome emitted |
| `/settle` → `success: true` + `transaction` | `settled` · `finalityClass: irreversible` · `railReference: transaction` |
| `/settle` → `success: false` (pre-broadcast, `errorReason` present) | `failed`, by `errorReason`: `insufficient_funds` or `counterparty_rejected` · stage `settle`; a transaction whose simulation failed (the chain would refuse it) `insufficient_funds` when the payer's balance is known to be short, else `counterparty_rejected` · stage `authorize`; an authorization the facilitator found malformed, mis-signed or not valid yet `credential_invalid`, or run out `credential_expired` · stage `authorize`; the facilitator's own fault `rail_unavailable` · stage `authorize`. A reason that may mean the money moved (a used nonce, a duplicate settlement, a transaction named, a transaction of the facilitator's whose send timed out) is `settlement_unknown` (§7.4) |
| `/settle` → `success: false` naming a `transaction` it broadcast, or with an `errorReason` saying this payment's authorization is already used or the facilitator already holds this transaction (`invalid_exact_evm_nonce_already_used`, `duplicate_settlement`) | `settlement_unknown` · cause `rail_unavailable` · stage `settle`: an earlier settle of it may have gone through; reconcile from the chain |
| `/settle` → `success: false`, `errorReason: settlement_pending`, naming the `transaction` it broadcast (x402's word for sent and not yet confirmed) | `pending` · `network` · stage `submit` · `finalityClass: conditional` · `railReference: transaction` (§10.4's broadcast row, §5.1); reconcile from the chain. Naming no transaction, nothing says it was sent: `settlement_unknown` · cause `timeout` |
| no settlement reply **after** the payment was sent (`/settle` timed out or unreachable, or the seller's answer lost) | `settlement_unknown` · cause `rail_unavailable` · stage `submit` · `reconcileBy` set; reconcile from the chain — never by re-broadcasting |
| authorization `validBefore` elapsed before settle | `failed` · `credential_expired` |
| `batch-settlement` deposit (with its first voucher), `/settle` → `success: true` + `transaction` | `escrowed` · `railReference: transaction` · `amountSettled`: the deposit (§5.5); then the request, `pending` · `counterparty`, with its voucher |
| `batch-settlement` voucher, taken by the seller (`success: true`, no transaction) | `pending` · `counterparty`, with its voucher (the channel and its running total): the receiver's to claim |
| the contract's `Claimed` event (read from the chain) | `settled` · `amountSettled: claimAmount`, resolving the requests up to its running total (`newTotalClaimed`) |
| the contract's `Refunded` (a cooperative refund) or `WithdrawFinalized` event | `released` · the amount back to the payer, resolving the requests no claim covered |

### 10.2 MPP (Challenge → Credential → Receipt)

| Rail event | POV outcome |
|---|---|
| `402` + fresh Challenge | `pending` · `payer_action` (pay the challenge) · `expiresAt` from the challenge |
| `402` after a credential, with a fresh challenge and a problem that names no fault of the credential (`payment-required`, `payment-action-required`, or none) | `pending` · `payer_action` · stage `authorize`: the row above, `actionDescriptor` `{"type": "challenge", "url": the resource, "challengeId": the fresh challenge's}`, `expiresAt` the fresh challenge's `expires`. With no fresh challenge to pay, or one that states no expiry, there is nothing to act on: `payment-required` is `failed` · `credential_invalid`, `payment-action-required` `failed` · `unsupported_capability` |
| `402` problem `malformed-credential` | `failed` · `validation_failed` |
| `402` problem `invalid-challenge` / `payment-expired` | `failed` · `credential_expired` · `request_new_challenge` |
| `402` problem `payment-insufficient` | `failed` · `insufficient_funds` |
| `402` problem `verification-failed` | `failed` · `credential_invalid` |
| `402` problem `payment-outcome-unknown` (the server can't tell either) | `settlement_unknown` · cause `rail_unavailable` |
| a session's `402` problem `session/insufficient-balance` or `session/amount-exceeds-deposit` | `failed` · `insufficient_funds`: the channel's deposit can't cover it |
| a session's `410` problem `session/channel-not-found` or `session/channel-finalized` | `failed` · `credential_expired` · `request_new_challenge`: open a new channel |
| `403` (credential consumed or policy denial; no new challenge) | `failed` · `counterparty_rejected` · `escalate_human` — terminal by design |
| any `4xx` after a push-mode credential (the payer broadcast the transfer itself, and it succeeded before the server was asked) | `failed` · `credential_invalid` · stage `authorize` · `fix_configuration`, though the value moved: `railDetail.mode` is `push`, `railDetail.txHash` names the transfer, and the server's problem is kept in `railDetail`. Nothing was bought and the server has the value: never pay again for it, and count it as spent, at the offer's amount (§9's exception). In pull mode (`railDetail.mode: pull`) the server broadcasts, so its refusal moved nothing: the rows above |
| `200` + `Payment-Receipt` (a charge) | `settled` · `railReference: receipt.reference` · class `irreversible` for Tempo/USDC methods, `reversible_window` for card methods |
| `200` + `PAYMENT-RESPONSE` (an x402 offer paid through an MPP client) | `settled` · `railReference: the response's transaction` |
| session `open` or `topUp`, answered with its transaction | `escrowed` · `railReference: the transaction` · `amountSettled`: what the signed transaction moves into escrow (§5.5) |
| session paid request: its voucher accepted (`200` + the session `Payment-Receipt`) | `pending` · `counterparty` |
| session settlement (the escrow's `Settled` event, read from the chain) | `settled` · `amountSettled: deltaPaid`, resolving the requests up to its running total |
| session close or withdraw (the escrow's `ChannelClosed`) | `settled` for what it paid the seller (`settledToPayee` less what earlier settlements paid), and `released` for `refundedToPayer` |
| a session step whose reply is lost, or a `5xx` after it | `settlement_unknown`; resolved from the escrow's events |
| session settlement with sub-cent forfeiture | `settled` with `amountSettled` = settled value |

### 10.3 Cards (Stripe-style object model)

| Rail event | POV outcome |
|---|---|
| `requires_payment_method` / `requires_confirmation` | `pending` · `payer_action` |
| `requires_action` (3-D Secure) | `pending` · `payer_action` · `actionDescriptor` = 3DS URL |
| `processing` | `pending` · `network` · `finalityClass: conditional` |
| `requires_capture` | stage `authorize` reached; `pending` · `counterparty` if awaiting merchant capture |
| `succeeded` | `settled` · `finalityClass: reversible_window` |
| `card_declined` (generic) | `failed` · `counterparty_rejected` |
| decline `insufficient_funds` | `failed` · `insufficient_funds` |
| `canceled` with no charge made, or a checkout the payer canceled | `cancelled` |
| a checkout (UCP, ACP) the business canceled: `canceled` in its answer to complete, or when it is asked again | `failed` · `counterparty_rejected` · stage `authorize` |
| refund or dispute on a captured payment | not an outcome: outside the vocabulary (§5.3) |

### 10.4 Generic on-chain

| Rail event | POV outcome |
|---|---|
| broadcast accepted (mempool) | `pending` · `network` · stage `submit` |
| confirmations below finality threshold | `pending` · `network` · `conditional` |
| finality threshold reached | `settled` · `irreversible` |
| dropped or reverted before finality | `settlement_unknown` → resolves to `failed` after the reconcile window |

### 10.5 AP2 — out of scope, on purpose

AP2 defines authorization *artifacts* (checkout and payment mandates, open and closed), not outcomes. A mandate is an input to stage `authorize`; a receipt names it in `intent.mandateRef` (PRF §3.7). AP2 contributes no terms to this vocabulary.

## 11. The outcome object

```jsonc
{
  "status":        "settled | failed | policy_blocked | cancelled | pending | settlement_unknown | escrowed | released",
  "stage":         "validate | authorize | submit | settle",
  "finalityClass": "irreversible | reversible_window | conditional | none",

  "pendingReason": "human_approval | payer_action | counterparty | network",   // iff pending
  "expiresAt":     "RFC 3339",                                                  // iff pending
  "actionDescriptor": { "type": "3ds | challenge | sign_mandate | escalation", "url": "…" }, // iff payer_action; escalation: the merchant asks the buyer to finish at its page

  "error": {                                                                    // iff failed or policy_blocked, or cause iff settlement_unknown
    "code":        "<§7 registry>",
    "retryable":   false,
    "retryAction": "<§8 enum>",
    "message":     "human-readable, non-normative"
  },

  "decisionId":    "…",          // iff policy_blocked, or pending for human_approval: the decision that refused or asked (PRF §3.8); a payment the verdict allowed has none
  "reconcileBy":   "RFC 3339",   // iff settlement_unknown
  "railReference": "txHash | charge id | receipt reference | trace number",
  "amountSettled": { "amount": "12.40", "currency": "USD" },

  "railDetail":    { /* informational only — programs must not branch on it, but for the exceptions in receipt format §3.1 */ }
}
```

## 12. Versioning and governance

- **Append-only within a major version.** New statuses, codes, reasons, and actions may be added after ≥30 days of public review. Renames and removals require a major version.
- **Deprecation notice ≥90 days.**
- **The registry is public**: this document plus a canonical JSON file. Gaps found in the field (§10 default rule) must be filed, never silently absorbed.
- **Conformance vectors**: each rail adapter ships test vectors (`rail event in → POV outcome out`). A `pov-conformance` runner validates any third-party adapter against the registry. The §10 tables are the reference vectors.

*In the library*: the registry is [`pov-registry.json`](pov-registry.json), written from the library's own tables (`linkhash.provo.spec.pov_registry`; the two are kept equal, and `provo pov-conformance --registry` prints it): every status (terminal or not), stage, finality class, pending reason and retry action (retryable or not), and every error code with its stages, `retryAction` and `retryable`, the one table (`spec/error_codes.py`) the builder writes and the verifier checks every `failed` and `policy_blocked` outcome against. The reference vectors are [`pov-vectors/`](pov-vectors/), one file per rail (`x402`, `mpp`, `cards`, `ucp`, `acp`), each `{"rail", "pov", "mapping", "vectors": [{"name", "row", "event", "expected"}]}`: a rail event in, the fields of the POV outcome it must map to out, by the §10 row it names, as far as §10 covers the rail and the library's adapter implements it (§10 has no UCP or ACP table: their checkouts follow §10.3's rows, paid with a card handler; a card's events are Stripe Issuing's authorizations, since the card rail holds the card). The runner is `provo pov-conformance MODULE:FUNCTION VECTORS.json…` (or `python -m linkhash.provo.conformance`): it loads the adapter's mapping by import path, a function from one event to its outcome (a POV object, or the library's `Outcome`), and checks each outcome is one POV allows (by the registry) and holds what its vector expects. Each of the library's rails has its own, `pov_outcome` (e.g. `linkhash.provo.rails.x402:pov_outcome`), the same functions its receipts are made with; a test runs it against every file.
