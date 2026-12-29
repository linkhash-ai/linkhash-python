# Provo Receipt Format (PRF) — 1.0

**Status**: 1.0 · normative statements are marked MUST/SHOULD/MAY · `schemaVersion` `"prf/1.0"`
**Depends on**: Provo Common Vocabulary (entities), POV 1.0 (outcomes)
**Audience**: adapter authors, auditors, tooling builders, anyone who needs to *verify* a payment without trusting Provo

> A receipt is the answer to one question — **"what exactly happened to this payment?"** — expressed so that any third party can check it without calling Provo, without trusting the rail, and without the agent's cooperation.

---

## 1. Goals

1. **One shape for every rail.** x402, MPP, ACP and UCP checkouts, cards: same envelope, same fields, same verification program. Rail differences live only inside `railDetail`.
2. **Self-proving.** A receipt carries its own integrity (content address), its own origin (signature), and its position in history (link). Verification is local math.
3. **Honest about failure.** Blocked, failed, canceled and unresolved payments are receipts too. Evidence of *restraint* is as valuable as evidence of spend.
4. **Protocol-fat-free.** Nothing in the top level assumes HTTP, blockchains, card networks, or any particular challenge flow.
5. **Callable history.** Receipts are integrity-linked; a verifier can prove two things about a ledger — *nothing was edited* and *nothing was deleted* before its newest receipt. Receipts gone from its end show only with anchors (§8.3).

## 2. The lifecycle — how a receipt works

```
Intent + Offer
      │
      ▼
Verdict  ──deny──▶  receipt(status=policy_blocked)        (§6, ex. 3)
      │ allow
      ▼
Attempt ──▶ adapter speaks rail protocol
      │
      ▼
Outcome (POV)  ─── uncertain? ──▶ status=settlement_unknown  ──▶ later: resolution receipt (§6, ex. 4)
      │
      ▼
Receipt assembled ──▶ canonicalize (RFC 8785) ──▶ hash ──▶ link ──▶ sign ──▶ append
```

Assembly steps, in order, every time:

1. **Assemble** — the library fills every normative field from the Attempt's data. A rail's adapter supplies only what the rail said: the offer, the `Outcome`, `railReference` and `railDetail`.
2. **Link** — `prevReceiptHash` is copied from the previous receipt's `receiptHash` (or `"genesis"` for the first). It is set before hashing, so the hash covers the link, and the ledger is ordered and tamper-evident as a whole.
3. **Canonicalize** — the object minus `receiptHash`, `signature` and `countersignatures` is serialized with RFC 8785 (JSON Canonicalization Scheme): sorted keys, no whitespace, fixed number forms. This is what "the same bytes" means.
4. **Hash** — `receiptHash = SHA-256(canonical)`. The hash is the receipt's content address; identical receipts are identical hashes, and one edited byte changes it.
5. **Sign** — the agent's Ed25519 key signs `receiptHash`; the signature is stored alongside, not included in what's hashed.
6. **Append** — whoever keeps the ledger appends the receipt to it (§4).

Verification, by any stranger with the public key:

```
for each line in ledger:
    recompute SHA-256(canonical(receipt minus {receiptHash, signature, countersignatures}))
    assert equals receipt.receiptHash            // not edited
    verify Ed25519(receiptHash, signature, pubkey) // from this agent's key
    assert receipt.prevReceiptHash == previous receiptHash  // nothing deleted before it, or reordered
```

If every check passes for every line, the claim "no receipt in this file was edited, and none before its last is missing" is proven — no service required. Two things it doesn't show: receipts removed from the end, which show only with anchors (§8.3), and a chain that isn't presented (§8.4).

The linking above (the link fields, the hash and the signature) is not particular to payments:
[Linked records](linkhash-linked-records.md) states it for a record of any type. A receipt is a linked record
of the type `prf/1.0`, and nothing there changes a receipt's bytes.

### 2.1 Every signature, exactly

| What | Signed bytes (Ed25519) | Stored as |
|---|---|---|
| A receipt | UTF-8 of `receiptHash`: `"sha256:<hex>"` | `signature: "ed25519:<hex>"` |

Key fingerprints are `"ed25519:" + hex(SHA-256(raw 32-byte public key))`.

**Countersignatures, outside the hash.** Others' signatures over a sealed receipt are added after it is sealed, in an
optional `countersignatures` list, so they are never part of what `receiptHash` covers: the hash is over the receipt
minus `receiptHash`, `signature` and `countersignatures`. Anyone can remove one; none can be forged, and each names
the `receiptHash` it is over. One kind is defined: a vault's settled countersignature, `{statement, signature}`, where
the statement (`"v": "vault-countersignature/1"`, `"type": "vault.settled"`) names the vault (`by`), the decision
(`decisionId`, `actionHash`), the `receiptHash`, what settled, and the payment as it settled on the rail; the
signature is the vault's identity key's, Ed25519 over the statement's canonical hash. Only a settled receipt whose
payment settled as approved is countersigned. When it settled otherwise, the receipt carries a mark in its place, with
no signature: `{"type": "vault.settled", "by", "receiptHash", "mismatch": the vault's reason}`. On a rail whose
settlement the vault doesn't countersign (a Stripe shared payment token's: Stripe doesn't say whether it was charged),
the mark says `"unsupported"` in place of `"mismatch"`: it says nothing either way, and a verifier skips it. A receipt
a resolve wrote (no verdict of its own) is countersigned under the receipt it resolves, and a payment channel's claim
under its deposit's approval.

**A verifier checks them** against the identity keys of the vaults it trusts, given apart from the receipt keys: each
signed countersignature on a receipt (a decision's `vaultCountersignature`, inside the hash, and each one in
`countersignatures`) is one of theirs, over what it is on (its `decisionId` and the receipt's `intent` and `offer`; its
`receiptHash`), and of the type that belongs there (`vault.approved` on a decision, `vault.settled` in
`countersignatures`). One that isn't fails the receipt; a mark, which carries no signature, is skipped. Since a settled one
can be removed without changing the hash, a verifier also says how many settled receipts still carry one, for whoever
checks to compare with what they expect.

**A vault's key replaced, or leaked.** The vault's key history, as the vault's operator publishes it, lists every key it has had (`{"keys": [{"key",
"installedAt", "retiredAt"?, "leakedFrom"?, "revokedAt"?}, …]}`), and a verifier may be given that history in place
of one key. Each countersignature names its key (`keyFingerprint`); a key may be given once only, plain or in a
history (given twice, the check is refused). A revoked key's countersignatures never hold. A retired or leaked key's hold only
when what they answer is dated before its retirement or its `leakedFrom`, whichever is earlier, by a third party: neither
the vault (its statement's own time is the key holder's word) nor the agent (the receipt, its local decisions' tokens
and its anchors are all signed with the agent's key, which a thief of both keys could use to backdate them). What
dates one is a policy service's decision token, checked against that service's keys (§3.8): its `iat` dates an
approved countersignature on its decision, and the latest such token on the receipt dates a settled one. With no such
token, a retired or leaked key's countersignature (one that verifies against that key, over what it is on) is not
counted, and the receipt still holds: a verifier reports it as uncounted, with its receipt and the reason (the vault's
key that signed it was retired, or leaked, and nothing but the agent dates it before then). A countersignature is
evidence beside the payment that anyone can remove, so leaving it uncounted is as safe as refusing it, and a vault's
routine key rotation leaves honest receipts whole. One dated after the retirement or the leak, a revoked key's, one by
a key not given, or one whose signature doesn't verify, fails the receipt.

**What a leaked key's settled countersignature proves.** A settled countersignature is dated by the receipt's
decision, not by the settlement: the decision token says when the payment was approved, and nothing third-party says
when the vault saw it settle. So whoever took a vault's key can still write `vault.settled` on any receipt decided
before `leakedFrom`, a payment that never settled included, and a verifier counts it (`countersigned`) as the vault's,
since nothing tells the two apart. On a receipt decided before a leak, such a countersignature proves no more than the
decision does: that the payment was approved in time. Whether it settled is the rail's to say, which `provo verify`
asks with `--check-on-chain`.

**Test vector (signing).** The key is the RFC 8032 private seed `000102…1f`. `body` is the receipt minus `receiptHash` and `signature`; the hashing and signing don't depend on which keys are present. It exercises key sorting by UTF-16 code units and non-ASCII text. An implementation is correct if it reproduces `canonicalUtf8`, `receiptHash` and `signature` byte for byte (Ed25519 is deterministic).

<!-- prf-test-vector:receipt -->
```json
{
  "privateKeySeedHex": "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f",
  "publicKeyHex": "03a107bff3ce10be1d70dd18e74bc09967e4d6309ba50d5f1ddc8664125531b8",
  "keyFingerprint": "ed25519:56475aa75463474c0285df5dbf2bcab73da651358839e9b77481b2eab107708c",
  "body": {
    "receiptId": "rcpt_vector_1",
    "prevReceiptHash": "genesis",
    "amountSettled": { "currency": "USDC", "amount": "0.08" },
    "intent": { "to": { "url": "https://api.example.com/data" }, "purposeHash": null },
    "note": "café €1"
  },
  "canonicalUtf8": "{\"amountSettled\":{\"amount\":\"0.08\",\"currency\":\"USDC\"},\"intent\":{\"purposeHash\":null,\"to\":{\"url\":\"https://api.example.com/data\"}},\"note\":\"café €1\",\"prevReceiptHash\":\"genesis\",\"receiptId\":\"rcpt_vector_1\"}",
  "receiptHash": "sha256:9cd7c32c15f3cc38dd88a8f42f4ecfbad0000e73b0c6fe16ff5d3f728ae3a26f",
  "signature": "ed25519:8caae2f29d3e2293985987e48e0254a3ce26f71e70d11f168b6c1fed89274b518f1620b630749792607a10d6b5c252bb8b04bcfc4cf9868377c42a00f645e10d"
}
```

**Test vector (linking).** Two receipts made with the same key: the first links to `"genesis"`, the second to the first's `receiptHash`. An implementation is correct if it reproduces both `receiptHash` and `signature` values.

<!-- prf-test-vector:link -->
```json
{
  "privateKeySeedHex": "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f",
  "keyFingerprint": "ed25519:56475aa75463474c0285df5dbf2bcab73da651358839e9b77481b2eab107708c",
  "receipts": [
    {
      "schemaVersion": "prf/1.0",
      "receiptId": "rcpt_vector_link_1",
      "idempotencyKey": "vector-1",
      "agent": {
        "keyFingerprint": "ed25519:56475aa75463474c0285df5dbf2bcab73da651358839e9b77481b2eab107708c",
        "signer": "local"
      },
      "outcome": {
        "status": "settled",
        "stage": "settle",
        "finalityClass": "irreversible"
      },
      "amountSettled": {
        "amount": "0.01",
        "currency": "USDC"
      },
      "prevReceiptHash": "genesis",
      "receiptHash": "sha256:7b75570f77507cd61de9d841065ed6701be2da07fecde4e6fd17344b05c61277",
      "signature": "ed25519:d8637455b6f06572277576c025353380632fc09a84fd7806e4feb9291851ebad12fbc999af4ca481d4773096f396cb78cf6ece11196002a05600a6a3e17e2609"
    },
    {
      "schemaVersion": "prf/1.0",
      "receiptId": "rcpt_vector_link_2",
      "idempotencyKey": "vector-2",
      "agent": {
        "keyFingerprint": "ed25519:56475aa75463474c0285df5dbf2bcab73da651358839e9b77481b2eab107708c",
        "signer": "local"
      },
      "outcome": {
        "status": "settled",
        "stage": "settle",
        "finalityClass": "irreversible"
      },
      "amountSettled": {
        "amount": "0.01",
        "currency": "USDC"
      },
      "prevReceiptHash": "sha256:7b75570f77507cd61de9d841065ed6701be2da07fecde4e6fd17344b05c61277",
      "receiptHash": "sha256:f13296f6225e9b6cd0334707a247b4ee15dfa0ec5190325e9540b8f294280283",
      "signature": "ed25519:be370b25c95487eddaa2da0b834114708eae874879af0b439ed54f57bd56d5a255b448e512b802b53729a97ea4772e71f0f0ffdcdb93dba4c37459567bb86a05"
    }
  ]
}
```

## 3. The format (normative)

One JSON object. Blocked by plane. All timestamps RFC 3339 with milliseconds (§3.1, Times).

```jsonc
{
  // ─ identity ─────────────────────────────────────────────
  "schemaVersion":   "prf/1.0",
  "receiptId":       "rcpt_01a154784e2f…", // "rcpt_" and a UUIDv7 in hex: ids made later sort later
  "idempotencyKey":  "018f…",              // the caller's: one per payment, kept across its attempts
  "agent":           { "name": "rex/1.4.0", "keyFingerprint": "ed25519:3c9a…",
                       "signer": "local" },     // "local" | "remote": where the signing key is held
  "principal":       "org:acme",            // null when not given; who the agent acts for: an opaque id, never a name or an email

  // ─ intent plane ─────────────────────────────────────────
  "intent": {
    "to":            { "url": "https://api.marketdata.example/company/AcmeCorp" },
    "maxMoney":      { "amount": "0.25", "currency": "USDC" },
    "purposeHash":   "sha256:5f21…",           // the purpose, hashed (§3.1, Purpose); null when none was given
    "mandateRef":    null,
    "mandate":       null,                   // the mandate itself, as signed (§3.7); mandateRef hashes it; null when kept beside
    "purpose":       "daily briefing"        // optional: the purpose as written, only when the payer's config opts in (§3.1)
  },

  // ─ terms plane ──────────────────────────────────────────
  "offer":  null | {
    "amount":        { "amount": "0.08", "currency": "USDC" },
    "rail":          "x402",
    "offerRef":      "…",                       // challenge/requirements id
    "expires":       "2026-10-19T14:02:12.000Z",
    "network":       "eip155:8453",             // where the rail settles (CAIP-2 for chains); null if the rail has none
    "payTo":         "0x83f5…"                  // the account the counterparty asked to be paid to
    // a key PRF doesn't name may follow (a UCP checkout's "stripeProfile"): allowed, never read by normative logic
  },

  // ─ authority plane ──────────────────────────────────────
  "verdict": {                                  // null when nothing decided (§3.5)
    "kind":          "allow | deny | ask",      // the answer, combined from its decisions (§3.8)
    "decisions": [                              // each policy that decided, in the order checked (§3.8)
      {
        "kind":          "allow | deny | ask",
        "decisionId":    "dec_01a1547846e9…",   // minted by whoever decided: the policy service, or the library
        "policyId":      "trip-42",             // which policy decided, as it was named (§3.8); null for a rail's controls and a mandate
        "policyMode":    "local | shadow | enforce",
        "policyVersion": 1,
        "reasons":       [],
        "decisionToken": null,                  // its signed decision token, when whoever decided signed one (§3.8); else null
        "vaultCountersignature": { … }          // optional: a vault's approved countersignature of it (§3.8)
      }
    ]
  },

  // ─ attempt/execution ────────────────────────────────────
  "attempt":  { "attemptNo": 1, "rail": "x402" },  // which try of the payment, from 1 (§3.1, Attempts); rail null when a policy or the mandate refused it, or it waits for a person's approval

  // ─ outcome (POV object, verbatim) ───────────────────────
  "outcome": {
    "status":        "settled",
    "stage":         "settle",
    "finalityClass": "irreversible"
    // error{}, pendingReason, reconcileBy… per POV §11
  },
  "amountSettled":  { "amount": "0.08", "currency": "USDC" },
  "railReference":  "0x7f3a…9c1b",
  "amountReported": null,                      // the rail's own report of the amount, when it gives one (§3.4)
  "anomalies":      null,                      // e.g. ["settled_above_offer"] (§3.4)

  // ─ rail-private, informational only ─────────────────────
  "railDetail": { "rail": "x402", "network": "eip155:8453", "scheme": "exact", "facilitator": "…" },
                 // over the size limit: { "omitted": "receipt_size_limit", "sha256": "sha256:…", "bytes": 81234 } (§3.1)

  // ─ integrity ────────────────────────────────────────────
  "timestamps": {
    "createdAt":       "2026-10-19T14:02:11.031Z",
    "policyAt":        "2026-10-19T14:02:11.049Z",
    "railSubmittedAt": "2026-10-19T14:02:11.083Z",
    "finalAt":         "2026-10-19T14:02:12.911Z"
  },
  "latencyMs":       1880,
  "assurance":       ["linked"],         // optional: the tiers it takes part in (§8.6); absent means ["signed"]
  "prevReceiptHash": "sha256:81aa…e2",
  "receiptHash":     "sha256:c4f2…",     // computed as §2 steps 3 and 4
  "signature":       "ed25519:4a8b…",    // over receiptHash
  "countersignatures": [ … ]             // optional, outside the hash: others' signatures over receiptHash (§2.1)
}
```

### 3.1 Field rules

| Rule | Statement |
|---|---|
| Completeness | Every normative key is **present**, even when `null`. Absence is a schema violation; `null` is information. That holds inside the objects too: `agent` (`name`, `keyFingerprint`, `signer`), `intent` (`to`, `maxMoney`, `purposeHash`, `mandateRef`, `mandate`), `offer` when not `null` (`amount`, `rail`, `offerRef`, `expires`, `network`, `payTo`), `verdict` and each of its decisions (§3.8), `attempt` (`attemptNo`, `rail`), `outcome` (`status`, `stage`, `finalityClass`, and what POV asks of its status), `timestamps` (`createdAt`, `policyAt`, `railSubmittedAt`, `finalAt`), and each amount (`intent.maxMoney`, `offer.amount`, `amountSettled`, `amountReported`: `amount` and `currency`) when not `null`. `agent`, `intent`, `intent.to`, `attempt`, `outcome` and `timestamps` are objects, never `null`. A key PRF doesn't name is allowed (except in `verdict`, §3.8), and normative logic MUST NOT read it |
| Secrets | Nothing reversibly sensitive: key material never; `purpose` hashed by default (`purposeHash`: Purpose, below), raw opt-in per config (`intent.purpose`, beside the hash); `credentialRef` allowed, `credential` never, but for a payment channel's signed voucher (`railDetail.voucherSignature`), which claims from that channel's escrow alone, and, on Solana, the payer's signature on the transaction, which pays nothing by itself. A mandate (§3.7) may hold personal data, and inside the hash it stays for good: a payer MAY keep it beside the receipt instead (`intent.mandate` `null`, `mandateRef` inside) |
| `railDetail` | Informational. **Normative logic MUST NOT read it**, with three exceptions: the resolution rule's fields (§3.3: `resolvesReceiptId`, and a payment channel's `channelId`); the fields that tell a channel's deposit from what is spent from it, so a limit counts the money once (`channelAction`, `sessionAction`, `cumulativeAmount`, `resolvesVia`); and MPP's push mode (`mode` and `txHash`: [outcome vocabulary](provo-outcome-vocabulary.md) §9). A rail's own checks may read their rail's fields, to refuse a receipt whose detail contradicts it |
| Size | A receipt MUST be ≤64 KiB canonicalized; heavier rail data goes behind a hash reference: over the limit, `railDetail` is `{"omitted": "receipt_size_limit", "sha256": "sha256:<hex>", "bytes": <n>}`, the SHA-256 of the full `railDetail`'s canonical form (§2's RFC 8785) and its size in bytes, and an error's `message` is cut to 512 characters. Whoever keeps the full detail shows it, and anyone hashes it again to check it is the one named. A verifier refuses a larger receipt. The limit is on what was signed, so countersignatures added beside it later don't count |
| Money | Decimal strings only; `"0.08"`, never `0.08`. A writer writes digits, and a point with digits after it if any (`"1"`, `"0.08"`): no sign, exponent, space or underscore. A price that can't be written so, such as one below zero, is `null`. *In the library*: `Money` refuses any other string |
| Principal | An opaque id (`"org:acme"`): at most 200 printable characters, no spaces. Never a name or an email: anyone who reads the receipt reads it. `null` when the payer gives none |
| Times | Each of `timestamps` (`createdAt`, `policyAt`, `railSubmittedAt`, `finalAt`) is an RFC 3339 date-time with its offset (`Z` or `±hh:mm`), or `null`: a time with no offset, a date alone, or another ISO 8601 form is malformed, since which instant it means would depend on the reader's zone. A library writes UTC with milliseconds and `Z`. A payment handed to its rail (`outcome.stage` `submit` or `settle`: POV §4, so `settled`, `escrowed`, `released`, `settlement_unknown`, and a `pending` or a failure at those stages) says when, in `railSubmittedAt`: a receipt at those stages without one is malformed. At `validate` or `authorize` it says when the payment was sent, if it was (a seller that answered it with a fresh `402`, say), and is `null` if nothing was sent. For a card, it is when the card was handed over to pay, whether or not anyone charged it |
| Idempotency key | `idempotencyKey` is a non-empty string: the caller's key for the payment, the same on every receipt of it (its attempts, and what resolves them). A receipt without one is malformed |
| Attempts | `attempt.attemptNo`, an integer from 1, numbers the tries of one payment, 1, 2, 3… in the order tried: each try of one Intent against one Offer (Vocabulary: Attempt) is its own receipt, under the payment's one `idempotencyKey`. A receipt that resolves another (§3.3) keeps that one's `attemptNo` |

**Purpose.** By default `purposeHash` is `"sha256:"` and the lowercase hex SHA-256 of the purpose's UTF-8: anyone shown the purpose can check it. A plain hash of a short purpose can be guessed by hashing likely purposes, so a payer MAY write it another way, as long as `purposeHash` is a string that names its scheme by prefix, or `null` when no purpose was given. One such way: salted with the receipt key, one salt per payment, `"sha256:" + hex(HMAC-SHA256(salt, purpose as UTF-8))`, the salt being the receipt key's own Ed25519 signature (the raw 64 bytes) over the 23 bytes `linkhash purpose salt/2`, a line feed (0x0A), and the payment's `idempotencyKey` as UTF-8. Ed25519 is deterministic, so a payment's salt is the same for each of its receipts, needs no storage, and only the key's holder can make it; to prove a purpose, its holder shows the purpose and that payment's salt, and anyone checks the salt as that signature against the key in `agent.keyFingerprint` and the receipt's `idempotencyKey`, then computes the HMAC again. A salt shown for one payment confirms no guess at another payment's purpose, and two payments with the same purpose have different hashes: one salt for every receipt a key signs would give both away. A verifier never reads `purposeHash` to decide whether a receipt holds.

*In the library*:

- **Purpose:** `pay(..., purpose=…)`, `apay` and `payment(purpose=…)` take it (at most 1024 characters). How it becomes receipt content is one small interface the caller can replace, `setup(personal=…)`: `kept(kind, value, signer, *, idempotency_key) -> (the receipt's fields, what to keep beside it)`, called with kind `"purpose"` (`linkhash.provo.spec.personal`). The default, `PlainPersonal`, is the plain hash above, with `intent.purpose` too when the config says `receipts.purpose: "raw"` (`setup()` then logs a warning that receipts carry the purpose as written). `provo.SaltedPersonal()` is the salted way above, each payment's salt made once per receipt signer object and kept in memory while that object lives, for its newest 256 payments; it keeps the purpose and its payment's salt beside each receipt. What an implementation keeps beside is on the `Receipt` object (`receipt.beside`), outside the receipt and its hash. A policy's decision token hashes the intent with its `purposeHash` (§3.8).
- **Mandate:** the AP2 presentation goes through the same interface, kind `"mandate"`, its value what `intent.mandate` carries (§3.7). `PlainPersonal` keeps it inside, and logs a warning once per process that inside the hash it stays for good, pointing at an implementation that keeps it beside. `SaltedPersonal` keeps it beside: `intent.mandate` is `null` and the presentation is `receipt.beside["mandate"]`. `mandateRef` is the library's either way, computed from the presentation the same, so where the mandate went doesn't change what binds the receipt to it. A store with `beside(receipt_id, values)` is given what is beside each receipt once it is kept (`apay(store=…)`).
- **Principal:** the config's `agent.principal`, or `setup(principal=…)`, on every receipt the rails it made write; `payment(principal=…)` in a block of your own. Checked when it's read.
- **Attempts are numbered per call.** One `pay()` or `apay()` call numbers the receipts of its tries 1, 2, 3… (a block that writes two receipts, a deposit and its request, is one try). The library keeps nothing between calls, so a second call under the same `idempotencyKey` starts at 1 again: the receipts' order in the chain, and their times, say which came first. A `payment()` block of your own is attempt 1.
- **Size:** the full `railDetail` a receipt names by its hash is given back on the `Receipt` object, `receipt.full_rail_detail`, outside the receipt and its hash: keep it beside the receipt to show it later. A `Receipt` read again from its JSON doesn't have it.
- **Unknown keys:** a key PRF doesn't name is allowed; the library writes two: `offer.stripeProfile` (a UCP checkout's Stripe profile), which only the rail's checks and a vault read, and `offer.transferMethod` (`permit2`, when an x402 seller has its token moved by Permit2), which a policy and a vault read.

### 3.2 Agent identity and keys

- **The receipt key is the agent's identity.** A receipt is signed with an Ed25519 key, and names it: `agent.keyFingerprint` is that key's fingerprint (§2.1). `agent.name` is a label the payer chose; nothing is proven by it.
- **`agent.signer`** says where the key is held: `local` (in the payer's process) or `remote` (a KMS, an HSM, a signing service). The signature is the same either way.
- **An agent may have any number of chains.** An agent running as several instances has one chain for each, all under its name and key, so a whole chain that isn't presented can't be missed. A verifier MAY be asked for one agent, one key, one ledger: it then refuses a second chain under any of one agent's keys, and a pass means one history for each agent, whole but for receipts removed from its end (§8.3).
- **A key replaced keeps its chain.** No receipt names a successor. Every signature names its key (`agent.keyFingerprint`, a token's `iss`, a vault countersignature's `keyFingerprint`), and the chain carries on under the new key: the next receipt is signed with it. Nothing is asked of the old key, which may have expired or been destroyed. The verifier is given each agent's keys in order, oldest first; keys given apart are different agents. A chain takes only its own agent's keys, and a replaced key signs nothing after the new one has, so an old key that leaks can't add to the history. A policy service's approval made for the old key still checks on a receipt signed with the new one. A local policy's token is issued with the receipt's own key (§3.8). Which keys are an agent's, and in what order, comes from outside the receipts: from whoever registers the agent's keys (Linked records §4.2).

*In the library*: the signer is anything with the `RecordSigner` interface (`LocalSigner` for a key held as bytes; a remote signer says `remote`). One chain per agent is `verify(…, one_chain_per_key=True)` (`provo verify --one-chain-per-key`). An agent's keys in order are `verify(receipts, [[old, new]])` (`--receipt-signer-key old.pub,new.pub`).

### 3.3 The `resolves` rule (how the unknown gets fixed)

A receipt's hash may never change, so a `settlement_unknown` receipt does not get edited. Resolution produces a **new receipt**: `status` carries the terminal answer, `railDetail.resolvesReceiptId` points at the unknown one. The ledger shows the *inquiry*, not a rewrite — which is exactly what an auditor wants to see. The resolution keeps the `principal`, the `purposeHash` (and `purpose`), and the `attempt.attemptNo` of the receipt it names: it answers that attempt, it isn't a new one.

**One resolution may cover several receipts of a payment channel** (POV §5.5), whose receipts each name it in `railDetail.channelId`. A settlement resolves every pending request whose voucher's running total it covers, naming the last of them in `resolvesReceiptId`: a voucher's total includes every request before it, so the earlier ones are covered too. A release resolves the requests no settlement covered, naming the last. Each receipt is still resolved at most once, and a resolution keeps the idempotency key of the receipt it names.

### 3.4 Anomalies: settled, but not as agreed

A payment that settles for more than was agreed stays `settled`. The library marks it in `anomalies`, a sorted list computed from the receipt's own amounts just before signing:

| Entry | When |
|---|---|
| `settled_above_offer` | `amountSettled` > `offer.amount` |
| `settled_above_ceiling` | `amountSettled` > `intent.maxMoney` |
| `settled_in_other_currency` | `amountSettled`'s currency differs from `offer.amount`'s or `intent.maxMoney`'s |
| `settled_amount_mismatch` | `amountReported` is set and differs from `amountSettled` |

`amountReported` is the rail's own report of the amount (an x402 facilitator's settle response), whenever it gives one; `amountSettled` is the best-known amount that moved. Verification recomputes the list and fails if it differs. `anomalies` is `null` when there's nothing to flag.

### 3.5 Verdicts from a rail's built-in controls

Some rails' payer-side clients have built-in spend controls (for example, the x402 client's per-payment caps, token allowlist and payment policies). When those controls decide, the receipt records their decision as one of the verdict's decisions (§3.8): `policyMode: "local"`, a locally minted `decisionId`, `policyId: null` (the controls are the rail's, not a policy's), and `reasons` naming the control. A refusal by them is `policy_blocked` (POV §10.1). When no control or policy ran, `verdict` is `null`.

### 3.6 No receipts for money coming back

A refund, chargeback, dispute or return happens to a settled payment later, outside the payer's library (POV §5.3), so it gets **no receipt**: a chain records what was paid, and only what went through the library. The settled receipt's `railReference` is the payment's own id on its rail, which is what a lookup asks about. A check that money back would explain (spend under a mandate's budget, §3.7) reports the gap as a flag, not a finding, until a lookup says what came back.

### 3.7 The mandate travels with the receipt

A receipt the user's mandate decided carries the mandate itself in `intent.mandate`, not only its hash in `intent.mandateRef`. A mandate decides only where the rail carries it (a UCP checkout under UCP's AP2 extension), and only after the agent's policies allowed the payment (§3.8). So a chain of receipts checks itself: a verifier needs the receipts, the agent's public key, and the public keys of the mandate issuers it trusts. It needs no file from the agent besides the receipts.

- **What's in it:** for AP2, the presentation the agent signed for this payment (`<open mandate>~~<closed mandate>`): the user's open mandate, signed by the issuer, and this payment's closed mandate, signed by the agent's AP2 key. `mandateRef` is `ap2:<hash of the open mandate>:<hash of the closed mandate>`, so each half must match its hash.
- **Every receipt carries its own.** Every receipt the mandate decided carries its presentation, one it refused (`policy_blocked`) included, so no receipt depends on another being present. A payment a policy refused first was never put to the mandate, so its receipt carries none. A receipt that resolves one copies it.
- **Trust doesn't come with it.** The mandate proves itself only against an issuer's key, and the verifier supplies those keys. A mandate signed by a key the verifier doesn't trust is a finding, not a pass.
- **Or beside the receipt.** A mandate may hold personal data, and what is inside a receipt's hash can't be removed. So a payer MAY keep the presentation beside the receipt, outside its hash: `intent.mandate` is then `null` and `mandateRef` is as above, inside the hash, binding the receipt to the mandates by their own hashes. Whoever holds the presentation gives it to the verifier beside the receipt, and it is checked as if the receipt carried it: it must be the one `mandateRef` names. A receipt that resolves one (§3.3) keeps its `mandateRef`, and is checked with the presentation given for the receipt it resolves. *In the library*: `check_chain(…, mandates={receiptId: presentation})`, `MandateChecks(…, mandates=…)`, `provo verify --mandates`.
- **`null`** when no mandate checked the payment, or when it is kept beside. A receipt whose `mandateRef` names a mandate, with none inside and none given beside, can't be checked against it: it is no finding, and a verifier says its mandate checks weren't run.

### 3.8 Several policies, one verdict

More than one policy may decide a payment: a rail's own controls (§3.5), each policy the agent runs, and then the user's mandate (§3.7). The agent's policies are the umbrella over every payment: they decide first, and a mandate never decides without them. Policies nest: the innermost is checked first, then each one around it, until there are none; then, where the rail carries one, the mandate. The receipt's `verdict` keeps every decision, in the order made, in `decisions`, and gives the answer once, in `kind`:

- **`kind`** is `deny` if an enforced decision denied (checking stops at the first: nothing is signed), else `ask` if one asked, else `allow`. A `shadow` decision is recorded but never changes `kind`. Every decision that isn't `shadow` is enforced: `enforce` (a policy service's) and `local` (decided in the payer's process) alike.
- **`outcome.decisionId`** names the decision that refused (`policy_blocked`) or asked (`pending`, `human_approval`).
- **Every decision has a `decisionId`,** minted by whoever decided: the policy service, or the library, for its own policies and for a rail's controls.
- **Every policy's decision names it in `policyId`,** as the policy was named: a local policy by the developer, a policy service's by the service. So one chain can carry the payments of many policies, and each policy tells its own apart: a budget counts only the payments its policy decided. A rail's controls (§3.5) and a user's mandate (§3.7, named by `intent.mandateRef`) have `null`.
- **A decision token** may come with a decision of any kind: the signed, short-lived record of that one decision. A policy service signs every verdict it gives, so a refusal and an ask carry its token as an approval does: a receipt then proves that the service refused or asked, which the agent's own signature can't (the agent writes the receipt). A quote's decision carries none: it pays nothing, and the payment that follows is decided again. The policy service issues it; in local mode, the library issues one on an `allow` only, signed with the agent's key, and its `iss` is the agent's key fingerprint. Its `intentHash` is the SHA-256 of the canonical (§2.1) `{"intent": …, "offer": …}` as the receipt carries them, without the intent's `mandateRef` and `mandate`, so anyone can recompute it from the receipt. A policy judges the payment: it decides before the user's mandate does, and the mandate is bound by its own signature.
- **A token's form.** A compact JWS over EdDSA (Ed25519): `base64url(header) "." base64url(claims) "." base64url(signature)`, with the header (`{"alg": "EdDSA", "typ": "JWT"}`) and the claims as canonical JSON (RFC 8785). Its claims: `iss` (its issuer's key fingerprint), `decisionId`, `kind`, `policyId` and `policyVer` (the policy that decided, and its version), `agentFp` (the agent key it was decided for), `intentHash` (above), `org` (the principal, or `null`), `iat` and `exp` (Unix seconds: a token the library issues is good for 60 s), and `jti` (an id used once). A policy service's token may carry claims of its own beside these.
- **A vault's approved countersignature** may come with an `allow` it authorized a payment for, as the decision's
  `vaultCountersignature`: `{statement, signature}`, the statement (`"v": "vault-countersignature/1"`, `"type":
  "vault.approved"`) naming the vault (`by`), the `decisionId`, the token's `actionHash` (its `intentHash`), and which
  one authorization it made for them (`authorized`), signed with the vault's identity key as a settled one is (§2.1).
  A payment the vault won't countersign isn't sent; a decision whose payment wasn't sent may say `{"missing": why}`.
  An agent that keeps its own payment keys may choose to pay while its vault can't be reached; the decision then
  carries a mark in its place, with no signature: `{"type": "vault.approved", "by", "unreachable": why}`. Either is
  inside the receipt, so the receipt's signature covers it too.
- **A verifier checks each token** against its issuer's key, and against its receipt. Who may issue it is the decision's `policyMode`: a `local` decision's token is issued with the receipt's own key (`iss` is the receipt's `agent.keyFingerprint`); an `enforce` or `shadow` decision's is a policy service's, and checks only against the policy services' keys the verifier trusts, given apart from the receipt keys (the agent's own key never stands for a policy service, so an agent can't sign an approval and call it the service's). Then, against its receipt: the same `decisionId`, `kind`, policy (`policyId`) and its version (`policyVer`), and agent key (`agentFp`), the same `intentHash`; a token that lasts no more than 300 s, whoever issued it (`exp` − `iat` ≤ 300); and times that fit, with ±10 s of clock skew: the token issued before the payment was submitted (`iat` ≤ `railSubmittedAt` + 10 s), the verdict's first decision's token before the policies decided (`iat` ≤ `policyAt` + 10 s; a later decision's comes after `policyAt`, which records the first), and the payment submitted before the token expired (`railSubmittedAt` ≤ `exp` + 10 s). A payment handed to its rail (stage `submit` or `settle`) says when (§3.1, Times), so its token's expiry is always checked; a refusal, an ask, or a failure before anything was sent has no such time, so there is none to check. A payment sent and refused at `validate` or `authorize` carries the time, and is checked against it too. A self-issued token proves no more than the receipt does: a payment is bound to it only where a vault, outside the agent's trust boundary, refuses to sign without one.
- **A policy service's key replaced, or leaked.** The service publishes every decision key it has had, with `retiredAt` for one replaced and `leakedFrom` for one that leaked ([Service protocol](linkhash-service-protocol.md) §10.4), and a verifier may be given that history in place of plain keys. A key that is neither retired nor leaked checks any token it signed, and so does a key given with no history. A retired key checks only a token issued before its retirement (`iat` before `retiredAt`) that lasts no more than 300 s: `iat` is the key holder's word, so a backdated token is good for at most that long after the retirement. A leaked key checks none, whenever it was issued. A token its key doesn't check fails the receipt.
- **A policy service's decision carries its token, once its keys are given.** A decision in `enforce` or `shadow` mode that names its policy (`policyId`) says a policy service made it; without the service's token, that is the agent's word alone. So a verifier given the policy services' keys fails such a decision with no token, unless it is told the policy is one known not to sign: that policy's decisions then pass, are reported as unsigned, by policy, and are never taken as the service's. A verifier given no services' keys can't check a service's token, so a receipt that carries one fails; a service's decision with no token passes, and may be reported as unsigned. A `local` decision is the agent's own, signed or not.
- **A token is used once** (`jti` and `decisionId` are single-use). Across the receipts a verifier is given, one token's `jti`, and its `decisionId`, are on one payment's receipts only: those of one `idempotencyKey`, which may carry it again (the attempt and what resolves it, §3.3). Two payments carrying the same token fail. A receipt with no `idempotencyKey` is malformed (§3.1); one read without its schema (only its links checked) is a payment of its own, never one with another that has none.

*In the library* (`linkhash.provo.spec.tokens`, and `verify()`): the skew is `CLOCK_SKEW_SECONDS` (10). A token on two payments fails `verify` with "a decision token used for two payments: its jti … is on idempotencyKey … and …" (or its `decisionId`), naming the second payment's receipt, wherever it is among the chains given; receipts checked in separate calls (windows) are checked apart. The policy services' keys are `verify(…, policy_service_keys=…)` (`provo verify --policy-service-key`), and the policies known not to sign `verify(…, unsigned_policies=[…])` (`--unsigned-policy`); `Report.unsigned` counts, by `policyId`, the receipts that carry a policy service's decision with no token.

## 4. Storage convention (informative)

- PRF says nothing of where receipts are kept. A file of receipts is JSON Lines: one receipt per line, in any order, since the links give the order.
- A file may hold any number of chains, and one chain may be split over files: verifying a part of a chain takes the hash of the receipt before it (Linked records §4, Windows).
- *In the library*: it keeps no receipts. Each payment returns its receipts, and the caller keeps them and gives the next payment the hash of its newest (`prev_hash`), or gives `pay()` a store of its own that does both (`store=`). `provo verify RECEIPTS.jsonl` implements §2's algorithm on such a file (§7).

## 5. Interoperability statement

Nothing in PRF assumes Provo. Any payment producer may write PRF receipts; any consumer may verify them with `RFC 8785 + SHA-256 + Ed25519`. POV defines outcome values; PRF defines the envelope.

A verifier refuses a `schemaVersion` it doesn't know. *In the library*: `verify` reads `prf/1.0`.

---

## 6. Worked examples — same shape, four protocols

### Example 1 — x402, settled

```json
{
  "schemaVersion": "prf/1.0",
  "receiptId": "rcpt_01a154784e2f…",
  "idempotencyKey": "018f…",
  "agent": { "name": "rex/1.4.0", "keyFingerprint": "ed25519:3c9a…", "signer": "local" },
  "principal": "org:acme",
  "intent": { "to": {"url": "https://api.marketdata.example/company/AcmeCorp"},
              "maxMoney": {"amount": "0.25", "currency": "USDC"}, "purposeHash": "sha256:5f21…",
              "mandateRef": null, "mandate": null },
  "offer":  { "amount": {"amount": "0.08", "currency": "USDC"}, "rail": "x402",
              "offerRef": "req_8841", "expires": "2026-10-19T14:02:12.000Z",
              "network": "eip155:8453", "payTo": "0x83f5…" },
  "verdict": { "kind": "allow",
               "decisions": [ { "kind": "allow", "decisionId": "dec_01a1547846e9…", "policyId": "research", "policyMode": "local",
                                "policyVersion": 1, "reasons": [], "decisionToken": "eyJhbGciOiJFZERTQSJ9.…" } ] },
  "attempt": { "attemptNo": 1, "rail": "x402" },
  "outcome": { "status": "settled", "stage": "settle", "finalityClass": "irreversible" },
  "amountSettled": { "amount": "0.08", "currency": "USDC" },
  "railReference": "0x7f3a…9c1b",
  "amountReported": null, "anomalies": null,
  "railDetail": { "rail": "x402", "network": "eip155:8453", "scheme": "exact",
                  "facilitator": "https://facilitator.base.example" },
  "timestamps": { "createdAt": "2026-10-19T14:02:11.031Z", "policyAt": "2026-10-19T14:02:11.049Z",
                  "railSubmittedAt": "2026-10-19T14:02:11.083Z", "finalAt": "2026-10-19T14:02:12.911Z" },
  "latencyMs": 1880,
  "prevReceiptHash": "sha256:81aa…e2", "receiptHash": "sha256:c4f2…", "signature": "ed25519:4a8b…"
}
```

### Example 2 — MPP, settled, in part (note: the rails differ only inside railDetail/railReference)

```json
{
  "intent": { "to": {"url": "https://api.nlp.example/v1/summarize"}, "maxMoney": {"amount": "0.50", "currency": "USD"} },
  "offer":  { "amount": {"amount": "0.42", "currency": "USD"}, "rail": "mpp", "offerRef": "ch_9f2b" },
  "verdict": { "kind": "allow",
               "decisions": [ { "kind": "allow", "decisionId": "dec_01a154770c52…", "policyId": "acme/spend", "policyMode": "shadow",
                                "policyVersion": 42, "reasons": [], "decisionToken": "eyJhbGciOiJFZERTQSJ9.…" } ] },
  "attempt": { "attemptNo": 1, "rail": "mpp" },
  "outcome": { "status": "settled", "stage": "settle", "finalityClass": "reversible_window" },
  "amountSettled": { "amount": "0.42", "currency": "USD" },
  "railReference": "pi_3QeR…",
  "railDetail": { "rail": "mpp", "method": "stripe", "receiptMethod": "stripe" }
}
```

### Example 3 — policy says no, in part (nothing reached the rail, but it is provable)

```json
{
  "intent":  { "to": {"url": "https://merchant.example/checkout/sub_annual"},
               "maxMoney": {"amount": "899.00", "currency": "USD"}, "purposeHash": "sha256:77c0…" },
  "offer":   { "amount": {"amount": "899.00", "currency": "USD"}, "rail": "card" },
  "verdict": { "kind": "deny",
               "decisions": [
                 { "kind": "allow", "decisionId": "dec_01a1599ea2d7…", "policyId": "trip-42", "policyMode": "local",
                   "policyVersion": 3, "reasons": [], "decisionToken": "eyJhbGciOiJFZERTQSJ9.…" },
                 { "kind": "deny", "decisionId": "dec_01a1599ea2f0…", "policyId": "acme/spend", "policyMode": "enforce",
                   "policyVersion": 43, "reasons": ["card_cap_300", "needs_approval"], "decisionToken": "eyJhbGciOiJFZERTQSJ9.…" } ] },
  "attempt": { "attemptNo": 1, "rail": null },
  "outcome": { "status": "policy_blocked", "stage": "validate", "finalityClass": "none",
               "decisionId": "dec_01a1599ea2f0…",
               "error": {"code": "policy_denied", "retryable": false, "retryAction": "escalate_human"} },
  "amountSettled": null,
  "railReference": null,
  "railDetail": null
}
```

The trip's own policy allowed it; the organization's, checked next, refused, and the outcome names that decision. Nothing reached the rail, and the refusal is as provable as a payment.

### Example 4 — the unknown, then its resolution, in part

First receipt at T+0:

```json
{ "receiptId": "rcpt_01a1547646e0…",
  "outcome": { "status": "settlement_unknown", "stage": "submit",
               "error": {"code": "rail_unavailable", "retryable": false, "retryAction": "reconcile_first"},
               "reconcileBy": "2026-10-19T14:10:00.000Z" },
  "railReference": null }
```

At T+47s, the chain shows the payment's transaction. The ledger gains a receipt:

```json
{ "receiptId": "rcpt_01a15476fe78…",
  "outcome": { "status": "settled", "stage": "settle", "finalityClass": "irreversible" },
  "railReference": "0x2b8d…41f0",
  "railDetail": { "resolvesReceiptId": "rcpt_01a1547646e0…", "resolvesVia": "chain_query" } }
```

Nothing edited; the story is two receipts, and the ledger shows when certainty arrived.

## 7. Verify-side examples (what a third party runs)

```
$ provo verify receipts.jsonl --receipt-signer-key agent.pub
receipts file: receipts.jsonl
receipts: 41,902 in 1 chain        links: intact        signatures: all valid
first:   rcpt_01a069b7… (2026-09-04)    last: rcpt_01a15478… (2026-10-19)
statuses: failed 677 · policy_blocked 402 · settled 40,821 · settlement_unknown 2
result:  OK
```

It exits 0. When something doesn't hold, it exits 1. For a mandate, a payment the chain doesn't back, or a publication that isn't on its chain as recorded, a line after `result:` says so. For the receipts, their anchors and their publication records, the `result:` line names the first problem and where it is:

```
result:  BROKEN at rcpt_01a0c41e… (line 17204): <what doesn't hold>
```

It exits 2 when a check couldn't run: a file or a key it can't read, a package that isn't installed, a chain's node that didn't answer about a receipt, or a node for the publications that can't be read or wasn't given. When something doesn't hold and a check couldn't run, it exits 1. What stops it before the receipts are checked is different: a file or a key it can't read, or a missing package that a payment channel's vouchers need. Then it exits 2.

An auditor with only the agent's public key can reproduce every line of this, unless a policy service signed decisions in it: then its keys are needed too. Given more (the anchors, their publications, a vault's or a policy service's keys, the mandate issuers' keys), the report has a line for each (§8).

## 8. Assurance tiers

The guarantees in §2 compose into four tiers. They share the same receipts; they differ in **who holds the ordering**, and so in what a verifier can say is complete.

### 8.1 Terms

| Term | Meaning |
|---|---|
| Signed receipt | A receipt with its Ed25519 signature over its content hash (§2) |
| Linked ledger | Receipts each naming the hash of the one before (§2): a chain |
| Anchor | A signed document closing a window of a chain under one Merkle root (§8.3) |
| Publication | The newest anchors of many chains under one hash, written to a public, append-only medium (§8.5) |
| Witness | A second party, with a key of its own, that countersigns anchors (§8.5) |
| Independently verifiable | Checked with RFC 8785, SHA-256, Ed25519 and public keys alone |

### 8.2 Tier 1 — Signed receipts

Every receipt carries its signature. This proves *integrity* (not edited) and *origin* (this agent's key) for any receipt presented, and says nothing about completeness. It is the check for a receipt presented apart from its chain: its hash, its signature, its verdict, and nothing about the receipts around it.

*In the library*: every receipt it writes is also linked (§8.4), so there is no signed-only way of writing them; a receipt is checked on its own with `verify(…, links=False)` (`provo verify --each`).

### 8.3 Tier 2 — Anchored ledger

An **anchor document** closes a window of a chain, the receipts since the anchor before it, and is kept beside the receipts:

```jsonc
{
  "schemaVersion": "linkhash-anchor/1.0",
  "anchorId":      "anch_01a15479…",
  "agent":         { "name": "rex/1.4.0", "keyFingerprint": "ed25519:3c9a…" },
  "window":        { "fromReceipt": "rcpt_01a069b7…", "toReceipt": "rcpt_01a15478…", "count": 1284, "closedAt": "RFC 3339" },
  "root":          "sha256:…",        // Merkle root over the window's receiptHashes
  "prevAnchorRoot":"sha256:…",        // the root of the anchor before it; "genesis" for a chain's first
  "anchorHash":    "sha256:…",        // SHA-256 of the canonical form without anchorHash, signature and countersignatures
  "signature":     "ed25519:…",       // Ed25519 over anchorHash's text, as a receipt's is over its receiptHash
  "countersignatures": [ … ]          // optional, outside the hash: a witness's (§8.5)
}
```

- `root` is RFC 9162's Merkle Tree Hash over the window's `receiptHash` strings (UTF-8), in chain order: leaves hashed with a `0x00` prefix, pairs with `0x01`.
- An anchor's window is a stretch of one chain: a chain's first anchor starts at its first receipt, each next one right after the last, and each chain has its own anchors. An anchor is signed with the key that signed its window's last receipt: a window may span a key change (§3.2), and the replaced key may be gone by then.
- One receipt is shown to be in an anchored window with an RFC 9162 inclusion proof.

Verification at this tier: recompute each window's root from the presented receipts and check the anchor's hash, signature and link. It proves **nothing was deleted or edited in any anchored window**, the window's last receipts included. It says nothing about the receipts after a chain's newest anchor, and a verifier reports how many those are.

An anchor signed with the agent's own key holds against everyone but that key's holder, who could remove receipts and sign anchors again. It binds the holder once it is published where it can't be replaced, or countersigned by a witness (§8.5).

*In the library* (`provo.anchor()`, `verify(…, anchors=…)`, `provo verify --anchors`; `linkhash.core.anchors`; Linked records §4.1):

- **The caller anchors.** The library keeps no receipts, so it writes no anchor of its own accord and has no anchoring interval: whoever keeps the receipts calls `provo.anchor()` with a window's receipts when it chooses (a file's rotation, a day's end, every N receipts) and keeps the anchor beside them.
- A verifier given anchors reports how many hold, how many receipts they cover, and how many no anchor covers. For receipts and anchors since an earlier check, `continue_from` takes the root of the newest anchor checked then, beside the last receipt's hash.
- **Receipts say `["linked"]`, anchored or not.** §8.6's field lists tiers; every receipt the library writes is linked, the higher tier, whether or not anchors are also kept.
- Inclusion proofs are `prove_inclusion` and `included`.

### 8.4 Tier 3 — Integrity-linked ledger (the full mechanism, §2)

Per-receipt linking as in §2: the linking fields (`prevReceiptHash`, `receiptHash`) are in the envelope, and checking them needs nothing but the receipts and the public keys.

- **What linking proves.** An edited receipt (its hash), a forged one (its signature), a receipt removed from the middle of a chain (the next one's link names a hash that isn't there), two receipts on one parent (a fork), the same receipt twice, and an idempotency key that settled twice. Order is the links', so there is nothing to reorder.
- **What it can't.** Receipts removed from a chain's **end** leave a shorter chain that verifies: no link names what came after. That takes a commitment outside the chain: anchors (§8.3) catch it for every window an anchor covers, and hold against the signer too once published or countersigned (§8.5).
- **A chain that isn't presented.** An agent may have any number of chains, and its key may be replaced (§3.2): a verifier asked for one chain per agent refuses a second, and a pass then means one history for each agent, whole but for its end.

*In the library*: every receipt it writes is linked, and `verify()` is this tier's check.

### 8.5 Tier 4 — Witnessed: anchors published and countersigned

An anchor signed with the receipt key alone doesn't bind that key's holder (§8.3). Two things outside the holder's reach do, and neither replaces the linking: order and completeness stay offline-verifiable (§8.4), and a witness adds to that.

- **A publication.** A publishing service puts the newest anchor of each of many chains under one top hash and writes it to a public, append-only medium (a public chain). A verifier checks that a chain's publication records run on with none missing, that each proof puts an anchor it holds under its record's top hash, and, read from the medium, that each top hash was written by the publisher's address with none after it withheld. From then on nobody, the receipt key's holder included, can change the chain up to that anchor without it showing. The format is Linked records §4.3, so anyone can make one.
- **A countersigned anchor.** A witness (a vault, with an identity key of its own) countersigns an anchor (`vault.anchored`, Linked records §4.4): a second party's signature, which the receipt key's holder can't make, given for a chain's anchors in order only. The countersignature is kept with the anchor, outside its hash, so anyone can remove one and nobody can forge one: a verifier given the witnesses' keys checks each, and reports how many receipts the countersigned anchors cover. It needs no medium to check.

No party numbers or countersigns each receipt as it is made: a range is witnessed as complete at an anchor's grain.

*In the library* (`verify(…, anchors=…, publications=…)`, `provo.check_written()`, `provo verify --anchors --publications --publisher --publications-node`; `verify(…, anchors=…, vaults=…)`, `provo verify --anchors --vault-key`; `linkhash.core.publications`, `linkhash.core.publication_records`, `linkhash.core.anchor_witnesses`):

- **The library checks publications and makes none.** Making one (the tree over many chains' anchors and each chain's proof), writing it to the medium and keeping the records are a publishing service's; the library checks what is made (`linkhash.core.publications`: a chain's entry, `proof_problem()`, the medium's 68 bytes).
- A verifier reports how many publication records hold, how many receipts are under each chain's newest published anchor, and how many aren't yet. The publisher's address is given by the verifier's caller, from somewhere the writer can't quietly change; a record's own `publishedAt` isn't trusted, the time is read from the medium. The medium is named as CAIP-2 does and its namespace picks the reader: EVM chains (`eip155`) are read; any other is reported as not readable here.
- `Report.witnessed` counts the receipts under countersigned anchors.
- No receipt the library writes declares `witnessed` (§8.6).

### 8.6 Declaring the tier

Receipts MAY carry an optional envelope field `assurance: ["signed"]`, `["anchored"]`, `["linked"]`, or `["signed","witnessed"]` listing the tiers they participate in. Absence defaults to `["signed"]`. Downconverting an existing ledger (e.g., from linked to anchored-only) is forbidden in-place — a ledger's tier MAY only increase, and the increase is visible in the annotations.

The field is inside the receipt's hash. A verifier refuses one that isn't a non-empty list of distinct tier names, refuses a chain in which a receipt declares a lower tier than one before it (`signed` < `anchored` < `linked`; `witnessed` stands beside them), and reports how many receipts declare each tier. A receipt with no field reads as `signed` by the default, so a chain that gains the field only goes up.

*In the library*: it writes `["linked"]` on every receipt it makes, since each is linked to the one before it.
