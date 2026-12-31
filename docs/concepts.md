# How it works

This page explains what happens underneath `pay()`. It covers what one payment goes through, the words the guide uses, what Provo leaves to you, and what a receipt says.

[Getting started](getting-started.md) is enough to pay. Read this page to understand your receipts, or before you use the building blocks that `pay()` is made of.

**The building blocks** are four calls:

- `attach()`, on each rail's client.
- A `payment()` block around each payment.
- A `policy()`, given to each `attach()`.
- `mandate()`, opened as a block.

Use them directly for a flow that `pay()` doesn't make, or to see exactly what is recorded. Each rail's page shows them for that rail, starting with [Pay through x402](rails/x402.md#pay-through-x402).

Here is one payment on x402, step by step:

1. Your agent asks a seller for something. The seller answers **402 Payment Required**, with its price. That price is the **offer**.
2. Your x402 client checks the price against its **spend controls**. If a **policy** decides the payment, Provo checks the price against it too ([Your own limits](limits.md)). Then the client signs a payment with your **payer key**. With a client you attach yourself, a signer of yours or LinkHash's hosted vault (it is in early access: [join the waitlist](https://www.linkhash.ai/#join)), Provo never sees that key. When `provo.setup()`'s config names the key, Provo reads it, holds it in your process's memory and signs with it.
3. The seller hands the signed payment to a **facilitator**, a service that settles it on-chain. The seller then sends you the result, with what you bought.
4. Provo has watched each step through the SDK's hooks. It writes what happened as a **receipt**. The receipt says what you asked for, what the seller offered, what the spend controls and your policies decided, and the **outcome**.
5. Provo signs the receipt with your **receipt key**. It links the receipt to your previous one by that receipt's hash. The receipt key is separate from the payer key.
6. Anyone with the receipt key's public half can **verify** the chain. That checks every signature and every link, with nothing missing in between.

The other rails follow the same pattern. The rail's own SDK pays, and Provo writes the receipt. ACP has no SDK, so its calls go through your HTTP client, and a card is charged by the merchant.

## Words this guide uses

| Term | Meaning |
|---|---|
| **Receipt** | One signed record of one payment attempt, in the [Provo Receipt Format](../specs/provo-receipt-format.md) (PRF) |
| **Chain** | Your receipts, each holding the hash of the one before it, back to the first (`"genesis"`) |
| **Outcome** | What happened, in the [Payment Outcome Vocabulary](../specs/provo-outcome-vocabulary.md) (POV). It has a status (`settled`, `failed`, `policy_blocked`, `pending`, `settlement_unknown`, …), the stage the payment reached, and an error code when it failed |
| **Rail** | A way to pay. Provo has five: x402, MPP, ACP, UCP and cards |
| **Payment** | What Provo decides and records: one `payment()` block and its receipt. A `pay()` call is one payment, or one for each option it tries ([Pay on any rail](getting-started.md#pay-on-any-rail)). Limits count payments, so `max_per_tx` is the most one payment may charge |
| **Attempt** | One try of a payment on one option, which is one `payment()` block. A `pay()` call numbers its tries 1, 2, 3… in its receipts' `attempt.attemptNo` |
| **Principal** | Who the agent acts for. It is an opaque id such as `"org:acme"`, from the config's `agent.principal`, written on every receipt. It is never a person's name or email |
| **Purpose** | What a payment is for, given as `pay(purpose=…)`. The receipt carries it hashed, and carries the text itself only if the config asks ([The purpose, hashed](#the-purpose-hashed)) |
| **Transaction** | What a rail moves money with. That is an on-chain transaction, whose hash is the receipt's `railReference`, or a card's authorization and capture. One payment can make more than one, such as a card authorized and then captured. It can also make none of its own, such as a payment channel's voucher, which spends a deposit already made |
| **Facilitator** | x402's settlement service. It checks the signed payment and puts it on-chain. The public one, at x402.org, pays the gas on testnets |
| **Spend controls** | Your x402 client's own limits. By default they allow $1 per payment, and only tokens the client knows. Their decision is one of the decisions in the receipt's `verdict` |
| **Policy** | Your own limits on every rail, made with `policy()`. You give it where the rails are set up or attached, as `setup(policy=…)` or `attach(policy=…)`, and it decides every payment made through them ([Your own limits](limits.md)). Its decisions are in the receipt's `verdict`, each with a **decision token**, a signed statement of the decision. A local policy adds a token when it allows. A policy engine adds one to every decision |
| **Receipt key, payer key** | The receipt key signs receipts. It is an Ed25519 key made from 32 random bytes, which you keep. The payer key pays. It is your wallet's key, held by the signer you give the rail's SDK. That is one Provo makes when `setup()`'s config names the key, else your own, or the hosted vault's |
| **`railDetail`** | A rail's own fields on a receipt, such as network, payer and nonce. That rail's checks read them, and a few fields link receipts together ([receipt format](../specs/provo-receipt-format.md) §3.1) |
| **Mandate** | The user's signed limits for the agent, in AP2, the Agent Payments Protocol. A mandate decides the UCP checkouts that carry it, in its currency, after your policy ([AP2 mandates](mandates.md)) |
| **Anchor, publication, tier, identity** | What is kept beside the receipts, and what each proves. See [The taxonomy](taxonomy.md#the-words-in-one-place) |

## What Provo keeps, and what's yours

Provo keeps nothing between calls. It holds no receipts, no head of the chain, and no lock across payments. That keeps it small, and it leaves some rules to you.

The table lists each rule, what to do, and what catches a slip afterward. `verify` checks whatever your receipts can show.

| What Provo doesn't do | What to do | What catches a slip |
|---|---|---|
| Keep your receipts, or the newest one's hash | Store every receipt, then link the next one to it ([Managing your chain](your-chain.md#managing-your-chain)) | `verify` reports a gap |
| Make payments at once take turns on one chain | Make one payment at a time per chain, keep a chain per instance, or link each receipt when you save it ([Managing your chain](your-chain.md#managing-your-chain)) | `verify` reports a fork |
| Tell instances of one agent apart | Nothing. Many instances may share an agent's name and key, each with a chain of its own or on one shared chain ([Managing your chain](your-chain.md#managing-your-chain)) | `verify` reads an export of them all, and tells chains apart by their links only |
| Share a budget across processes | Run one process at a time per policy, or coordinate them yourself ([Several policies, and payments at once](limits.md#several-policies-and-payments-at-once)). Run one process per mandate ([What to check, and what Provo can't](mandates.md#what-to-check-and-what-provo-cant)) | For a mandate, `check_chain` reports spending past it. For a policy, nothing does, though each receipt shows the decisions it got |
| Tell two open purchases on one card apart | Resolve a pending purchase before the card pays again, or give each purchase or each instance its own card ([Cards](rails/cards.md)) | `CardChecks` reports a charge counted by two purchases, across every chain |
| Close the receipts left open (`settlement_unknown`, `pending`) | Call the rail's resolve for each, and save what it returns ([Open receipts: closing them](your-chain.md#open-receipts-closing-them)). Until then, the chain doesn't say whether that money moved, or what came back from a channel | Not `verify`, since an open receipt is a valid one. `report.statuses` counts them |
| Stop two resolutions of one receipt | Resolve each open receipt from one place ([Open receipts: closing them](your-chain.md#open-receipts-closing-them)) | `verify`, with the rail's checks, reports a receipt resolved twice |
| Stop a second payment under one idempotency key | Resolve a payment whose result is unknown before trying it again ([Open receipts: closing them](your-chain.md#open-receipts-closing-them)) | `verify` reports a key settled twice |
| Record a payment whose process died before its block ended (the crash gap) | Write your own note of the idempotency key before paying | On crypto rails, `check_on_chain` lists transfers that no receipt names |
| Notice that the newest receipts were deleted | Anchor your chain with `provo.anchor()`, and keep the anchors where the payer can't change them. Or keep each chain's newest hash there ([Anchors](your-chain.md#anchors-so-the-newest-receipts-cant-be-removed-unseen)) | `verify(…, anchors=…)` catches it for the receipts an anchor covers. Nothing catches it after the newest anchor, since nothing points past the newest receipt |
| Record refunds and disputes | Look them up when you need them, with `money_back` or `check_refunds`. They don't go through Provo ([Money that came back](your-chain.md#money-that-came-back-refunds-and-disputes)) | Nothing, since there is no receipt |

## What the receipt says

Every payment attempt gets a receipt. That includes one that settled, one that failed, one refused before signing, and one whose reply was lost. A refusal can come from your policy or from your x402 client's spend controls.

Where nothing was asked to be paid, there is no receipt. That is a request the seller didn't charge for, or a seller that couldn't be reached when first asked: `p.receipt` is `None`. When the seller couldn't be reached, `p.error` says why, and `p.raise_for_status()` raises it. When it asked for no payment, `p.error` is `None`, and nothing is raised.

The receipt below, and the outcome tables after it, are x402's. Every rail's receipt has the same fields, and each rail's page maps its own outcomes ([the rails](rails/README.md)).

### The whole receipt

Here is a complete receipt, as `p.receipt.to_dict()` returns it. It comes from a test payment of 0.01 USDC on Base Sepolia, made through the stub seller, so `railReference` is a placeholder.

The URL was changed to the docs' example, and the receipt was hashed and signed again with the docs' test key, so this copy verifies as printed. A test keeps its field names in step with what the library writes, and checks that it verifies.

<!-- receipt:sample -->
```json
{
  "schemaVersion": "prf/1.0",
  "receiptId": "rcpt_01a19ec4f8057cb15fbbda36790e88c7",
  "idempotencyKey": "brief-2026-11-02",
  "agent": {
    "name": "briefing-agent",
    "keyFingerprint": "ed25519:56475aa75463474c0285df5dbf2bcab73da651358839e9b77481b2eab107708c",
    "signer": "local"
  },
  "principal": "org:acme",
  "intent": {
    "to": { "url": "https://api.example.com/data" },
    "maxMoney": { "amount": "0.01", "currency": "USDC" },
    "purposeHash": "sha256:9565e67fe605c49d00b8d8a06b69226f485c734cc4c78d4c4b3a219486006c1a",
    "mandateRef": null,
    "mandate": null
  },
  "offer": {
    "amount": { "amount": "0.01", "currency": "USDC" },
    "rail": "x402",
    "offerRef": "sha256:f1d20be87fbb4020498a67681d7ea4fdf944ff27baffda2e9bd75e1de6733472",
    "expires": "2026-11-03T00:19:51.000Z",
    "network": "eip155:84532",
    "payTo": "0x1111111111111111111111111111111111111111"
  },
  "verdict": {
    "kind": "allow",
    "decisions": [
      {
        "kind": "allow",
        "decisionId": "dec_01a19ec4f7ff7fbf0152956a95d1891e",
        "policyId": null,
        "policyMode": "local",
        "policyVersion": null,
        "reasons": [],
        "decisionToken": null
      }
    ]
  },
  "attempt": { "attemptNo": 1, "rail": "x402" },
  "outcome": { "status": "settled", "stage": "settle", "finalityClass": "irreversible" },
  "amountSettled": { "amount": "0.01", "currency": "USDC" },
  "railReference": "0xabababababababababababababababababababababababababababababababab",
  "amountReported": null,
  "anomalies": null,
  "railDetail": {
    "rail": "x402",
    "sdkSpendControls": true,
    "network": "eip155:84532",
    "scheme": "exact",
    "asset": "0x036CbD53842c5426634e7929541eC2318f3dCF7e",
    "payTo": "0x1111111111111111111111111111111111111111",
    "amountAtomic": "10000",
    "transferMethod": "eip3009",
    "payer": "0x2222222222222222222222222222222222222222",
    "nonce": "0x4cee25c75946d2c612a128a2dfc8b9ce7bb356cb0933c64211cf8264d7201fff",
    "validBefore": 1793665191,
    "logged": ["success", "transaction"]
  },
  "timestamps": {
    "createdAt": "2026-11-03T00:17:51.098Z",
    "policyAt": "2026-11-03T00:17:51.103Z",
    "railSubmittedAt": "2026-11-03T00:17:51.108Z",
    "finalAt": "2026-11-03T00:17:51.109Z"
  },
  "latencyMs": 11,
  "assurance": ["linked"],
  "prevReceiptHash": "genesis",
  "receiptHash": "sha256:c743957a938bde7f7502d5cf7ccb5f8559cb1402a31d3c8e21d24da5e3897a3b",
  "signature": "ed25519:ab42164837e621fc831cf93c754793225704ba65ec6d53b82f8756455f61c357cb6adb15cd65f4975d1fc2b37737df1c249427abb8effa39054a7a9976f87809"
}
```
<!-- /receipt:sample -->

| Fields | What they say | Spec |
|---|---|---|
| `schemaVersion`, `receiptId`, `idempotencyKey` | The format version, a unique time-ordered ID, and your name for this payment | [PRF §3](../specs/provo-receipt-format.md) |
| `agent` | Your `agent_name`, the fingerprint of the key that signed, and where that key is held (`local` or `remote`) | PRF §3, §3.2 |
| `principal` | Whom the agent acts for, from the config's `agent.principal` or `setup(principal=…)`. It is an opaque id such as `"org:acme"`, or `null` when none is given | PRF §3 |
| `intent` | What you asked for. See the list after this table | PRF §3, §3.1, §3.7; [vocabulary B.1](../specs/provo-vocabulary.md) |
| `offer` | What the seller asked for: price, network, whom to pay, expiry, and `offerRef`, a hash of the seller's exact requirements. See the list after this table for how x402's expiry is counted | PRF §3; vocabulary B.2 |
| `verdict` | Every decision about the payment, in the order made, and `kind`, their combined answer. The deciders are your x402 client's spend controls, each `policy()` ([Your own limits](limits.md)), then the user's mandate where it applies. `null` when nothing decided. See the list after this table | PRF §3.5, §3.8; vocabulary B.3 |
| `attempt` | Which try of the payment this is, and the rail it was tried on. `attemptNo` counts 1, 2, 3… in the order one `pay()` call tried your options. A second call under the same key starts at 1 again. The rail is `null` when the payment was refused before reaching one. A receipt that resolves another keeps that one's number | PRF §3 |
| `outcome` | What happened, in POV's words: `status`, `stage` and `finalityClass`. A failure adds `error`, with its `code` and `retryAction` | [POV §5, §7, §12](../specs/provo-outcome-vocabulary.md) |
| `amountSettled`, `railReference` | What moved, and the on-chain transaction | PRF §3 |
| `amountReported`, `anomalies` | The facilitator's own figure, when it sends one, and flags when a payment settled for more than agreed | PRF §3.4 |
| `railDetail` | x402's own details, from an allowlist. See the list after this table | PRF §3.1; [Lost replies: `resolve()`](rails/x402.md#lost-replies-resolve) |
| `timestamps`, `latencyMs` | When the payment started, when the controls decided, when it was handed to the rail, and when the answer came | PRF §3 |
| `assurance` | What this receipt takes part in. It is `["linked"]`, since each receipt the library writes is linked to the one before it ([Checking receipts](your-chain.md#checking-receipts)) | PRF §8.6 |
| `prevReceiptHash`, `receiptHash`, `signature` | Its place in your chain (`"genesis"` for the first), its hash, and your key's signature over that hash | PRF §2, §2.1 |

More on the larger fields:

- **`intent`** holds the URL you requested and the most the payment could charge, `maxMoney`. That is the signed amount, or the amount your policy refused.
  - `mandateRef` is `ap2:<open mandate>:<closed mandate>` when the user's AP2 mandate decided the payment ([AP2 mandates](mandates.md)). Otherwise it is what you passed as `mandate_ref`, or `null`.
  - `mandate` is then the mandate itself, as signed for this payment, so the receipt checks itself ([What to check, and what Provo can't](mandates.md#what-to-check-and-what-provo-cant)). It is `null` when there is none, or when `setup(personal=…)` keeps it beside the receipt ([Where the mandate goes](mandates.md#where-the-mandate-goes)).
  - `purposeHash` is what you said the payment is for, hashed ([The purpose, hashed](#the-purpose-hashed)). It is `null` when you said nothing. When the config's `receipts.purpose` is `"raw"`, `purpose` is there too, as written.
- **`offer`** on x402 has no expiry time from the seller. An x402 seller states only how long its terms hold, `maxTimeoutSeconds`.
  - So the expiry counts from when the seller's 402 reached Provo. A quote and the receipt of paying it with `pay(q)` carry the same offer.
  - The deadline the SDK signs is counted from signing. It is in `railDetail` where the scheme has one, as `validBefore` or Permit2's `deadline`.
- **`verdict`** lists each decision with a `decisionId`, its `policyId`, its reasons and its `decisionToken`. `policyId` is `null` for the spend controls and for a mandate. A local policy adds a token when it allows. A policy engine adds one to every decision it made, refusals and asks included.
- **`railDetail`** holds the network, scheme, token and payer, and what identifies the payment on-chain: `transferMethod`, `nonce` and `validBefore`. `resolve()` reads these. `logged` names fields sent to your debug log instead of the receipt.
  - A receipt that would be over 64 KiB carries `{"omitted": "receipt_size_limit", "sha256": …, "bytes": …}` here instead, the hash and size of the detail.
  - `p.receipt.full_rail_detail` then holds the detail in full. Keep it beside the receipt to show it later.

Every field PRF requires is always present, and so is every key it requires of the objects in it: `agent`, `intent`, `offer`, `attempt`, `outcome`, `timestamps` and each amount. Such a field is `null` when there's nothing to say, and `verify` refuses a receipt with one missing ([PRF §3.1](../specs/provo-receipt-format.md)). Other keys are there only when they apply: `outcome` always has `status`, `stage` and `finalityClass`, but `error`, `pendingReason`, `expiresAt` and `reconcileBy` only when there is one. `assurance` is optional in PRF, and Provo always writes it.

A payment that didn't settle has the same fields, filled as far as it got:

- A payment stopped before signing has no `amountSettled` or `railReference`, and `railSubmittedAt` `null`, since nothing was sent. Its `verdict` says what your policy decided: `deny` when it refused, `ask` when a person must approve. It may be `null` when no policy was asked, as for a price above the quote. When a policy couldn't answer, `error.code` is `policy_unavailable`, and the verdict holds no decision of that policy's.
- A lost reply has its offer and verdict, but no `amountSettled` or `railReference`.

### The purpose, hashed

`pay(..., purpose="daily market brief")` writes what the payment is for to its receipts, hashed. The receipt's `intent.purposeHash` is `"sha256:"` and the hex SHA-256 of the purpose's UTF-8. Anyone shown the purpose can hash it again and compare.

A plain hash of a short purpose can be guessed, though. So keep personal data out of purposes, or choose how a purpose is written:

- **Salted, with `provo.setup(config, policy=…, personal=provo.SaltedPersonal())`.** Each payment has a salt of its own, which only your receipt key can make: its Ed25519 signature over the text `linkhash purpose salt/2`, a line break, and the payment's idempotency key. The same payment always gets the same salt, so nothing is stored.
  - The hash is `"sha256:" + hex(HMAC-SHA256(salt, purpose))`.
  - Each receipt's `beside`, read as `p.receipt.beside`, holds the purpose and its payment's salt, in hex. It is outside the receipt and its hash. Keep it to prove the purpose later.
  - Whoever checks first confirms the salt is your key's signature for that payment, with `linkhash.provo.spec.personal_salted.salt_holds(bytes.fromhex(salt), public_key, idempotency_key)`, the idempotency key read from the receipt. Then they hash again, with `SaltedPersonal().hash(purpose, salt=bytes.fromhex(salt))`.
  - Showing one payment's salt shows nothing about another's: its purpose can't be tested against that salt, and two payments with the same purpose have different hashes.
- **Your own object, as `personal=`.** It has `kept(kind, value, signer, *, idempotency_key)`, which returns the receipt's fields for the value and what to keep beside it, or `None`. For a purpose, the fields are the intent's, with `purposeHash`. It is asked about a user's AP2 mandate too, with kind `"mandate"` ([Where the mandate goes](mandates.md#where-the-mandate-goes)).
- **As written, with the config's `receipts.purpose` set to `"raw"`.** The purpose is written as `intent.purpose`, beside the hash, for anyone who reads the receipt. `setup()` logs a warning when this is set.

### Outcomes

Every receipt says what happened in `outcome`, the same way on every rail. It gives the status and the stage reached. A failure adds its POV code, what to do next (`retryAction`) and the rail's own words. Here is a payment whose authorization had expired:

```json
"outcome": {
  "status": "failed",
  "stage": "authorize",
  "finalityClass": "none",
  "error": {
    "code": "credential_expired",
    "retryable": false,
    "retryAction": "request_new_challenge",
    "message": "invalid_exact_evm_payload_authorization_valid_before"
  }
}
```

Two times on a receipt come from fixed defaults:

- **A lost reply's `reconcileBy`.** A `settlement_unknown` receipt says when to ask the rail again. It defaults to the receipt's `finalAt` plus 10 minutes.
- **A local decision token's lifetime.** A token your own policy issues is valid for 60 seconds. The payment must be sent within that time.

A decision token names the payment it decided by its `intentHash`. That is the SHA-256 of the canonical `{"intent": …, "offer": …}` as the receipt carries them, without the intent's `mandateRef` and `mandate`. Anyone can recompute it from the receipt ([PRF §3.8](../specs/provo-receipt-format.md)).

Each rail's page lists its own outcomes, with their POV codes: [x402](rails/x402.md#outcomes), [MPP](rails/mpp.md#outcomes), [ACP](rails/acp.md#outcomes), [UCP](rails/ucp.md#outcomes) and [cards](rails/cards.md#what-the-merchant-did-outcomes).
