# Linked records 1.0

**Status**: 1.0. Implemented in `packages/linkhash` (import `linkhash.core`).

A **linked record** is a signed JSON object that names the record before it. A reader holding only public keys
can tell that no record was edited, reordered or added by anyone but the key's holder, and that none before the
newest was removed. Records removed from a chain's end show only with anchors (§4.1).

This document states, for a record of any type, the linking that the Provo receipt format
([PRF](provo-receipt-format.md) §2) defines for payment receipts. Nothing in it changes a payment receipt: a
PRF receipt is a linked record of the type `prf/1.0`, hashed, linked and signed by the
rules here, which are PRF §2's: a receipt has the same bytes, hash and signature under either document.

## 1. A record

Every linked record, whatever its type, has:

| Field | Meaning |
|---|---|
| `schemaVersion` | The record's type and version (`prf/1.0`, `linkhash-statement/1.0`). It says how to read every other field |
| `receiptId` | The record's own id: `rcpt_` and a UUIDv7 in hex. A verifier reads any id of 1 to 128 printable ASCII characters with no spaces (`!` to `~`), and refuses any other, so an id can be printed as it is; and no two records it is given may share one |
| `prevReceiptHash` | The `receiptHash` of the record before it in its chain, or `"genesis"` for the first |
| `receiptHash` | `sha256:` and the lowercase hex SHA-256 of the record's canonical form (§2), without `receiptHash`, `signature` and `countersignatures` |
| `signature` | `ed25519:` and the lowercase hex Ed25519 signature over the UTF-8 text of `receiptHash` (71 bytes) |

A record also names the key that sealed it, as a fingerprint: `ed25519:` and the lowercase hex SHA-256 of the
raw 32-byte public key. Where it is named is the type's business (a payment receipt: `agent.keyFingerprint`; a
statement record: `ledger.keyFingerprint`). A record carries `timestamps.createdAt` (RFC 3339, UTC,
milliseconds, `Z`) when its type has one. A time a verifier reads is an RFC 3339 date-time with its offset (`Z` or
`±hh:mm`); one with no offset, a date alone, or another ISO 8601 form is refused, never read in the reader's own
zone.

The link fields have the names PRF gives them (`receiptId`, `prevReceiptHash`, `receiptHash`) whatever the record's
type, so there is one format and one way to follow it.

## 2. Sealing

1. Take the record without `prevReceiptHash`, `receiptHash`, `signature` and `countersignatures`.
2. Set `prevReceiptHash`.
3. Canonicalize with RFC 8785 (JCS). A record is I-JSON (RFC 7493): no floats, integers within ±(2^53 − 1), no
   surrogates or noncharacters in strings. Amounts and other decimals are strings.
4. `receiptHash` is the SHA-256 of those bytes.
5. `signature` is the sealing key's Ed25519 signature over the text of `receiptHash`.

A record that names a key other than the one sealing it is not sealed.

Whoever writes the chain keeps the records and the last hash. One key may write many chains (an agent running
as many instances), and a chain may hold records of several types.

## 3. Record types

A type tells a verifier:

| | |
|---|---|
| Its `schemaVersion` | Which records are its own |
| The sealing key | Where the record names the fingerprint of the key that sealed it |
| Its shape | The fields it reads, and what each must be |
| Its checks on one record | What must hold inside the record (a receipt: its outcome, anomalies and verdict; a statement record: §5) |
| Its checks on a chain | What must hold from one of its records to the next, in chain order |

## 4. Verifying

Given records in any order, the public keys, and the types to read:

1. Each record is readable: strict JSON (UTF-8, no duplicate keys, no `NaN` or `Infinity`), an object, with
   `receiptId`, `receiptHash` and `prevReceiptHash` as strings, a `receiptId` of 1 to 128 printable ASCII characters
   with no spaces (§1), and of a type the verifier was given.
2. Its hash is its canonical form's (§2): an edited record fails here.
3. Its signature verifies against the public key its type names: a forged record fails here. A key the
   verifier wasn't given is a failure, never a pass. Every record names the key that signed it.
4. No record appears twice, no two records share a `receiptId`, and the type's checks on the record hold.
5. Every `prevReceiptHash` is `"genesis"` or the hash of a record that was given: a missing record is a **gap**.
   No two records name the same previous record: that is a **fork**.
6. Each chain is followed from `"genesis"`, and the types' checks on the chain hold.
7. Each chain is one identity's, its keys only go forward, and its newest record isn't sealed by a replaced key,
   unless the verifier was told to accept that (§4.2).

**Windows.** A verifier that checked a chain before may check only what came since: it gives the hashes it
recorded then, and each window must start exactly at one of them. A chain that starts at `"genesis"` is then
refused unless `"genesis"` is given too.

**One chain for each identity.** Any number of chains may share an identity, so a chain that isn't given can't be
missed. A verifier may be asked for one chain per identity (`one_chain_per_key=True`): a second chain sealed by any
of the same identity's keys then fails, and a pass means one history for each identity, whole but for records
removed from its end (§4.1).

**Records on their own.** A verifier may be asked to check each record alone (`links=False`): steps 1 to 4, and
the types' chain checks on each record as a chain of one. Steps 5 to 7 aren't done, so it says nothing of what is
missing between or after the records given: for a record shown apart from its chain.

A verifier reports the first problem and where it is (a `receiptId`, or the record's position in the input). It
never raises on hostile input: a type's check, or a caller's, that fails on a record it can't read is reported as
the problem of that record or chain. A value from the records that a report names is quoted or escaped, so no
control character in it reaches whoever reads the report.

### 4.1 Anchors

Links show a record removed from a chain's middle, never from its end: what is left is a shorter chain that
verifies. An **anchor** closes a window of a chain, the records since the anchor before it:

```json
{ "schemaVersion": "linkhash-anchor/1.0", "anchorId": "anch_…",
  "agent": { "name": "…", "keyFingerprint": "ed25519:…" },
  "window": { "fromReceipt": "…", "toReceipt": "…", "count": 1284, "closedAt": "RFC 3339" },
  "root": "sha256:…", "prevAnchorRoot": "sha256:… | genesis",
  "anchorHash": "sha256:…", "signature": "ed25519:…" }
```

- `root` is RFC 9162's Merkle Tree Hash (§2.1.1) over the window's `receiptHash` strings, UTF-8, in chain order.
- `anchorHash` is the SHA-256 of the anchor's canonical form (§2) without `anchorHash`, `signature` and
  `countersignatures` (§4.4); the
  signature, over `anchorHash`'s text, is by the key that sealed the window's last record (`toReceipt`), which
  `agent.keyFingerprint` names. A window may span a key change (§4.2): the replaced key may no longer exist.
- `prevAnchorRoot` is the `root` of the anchor before it, or `"genesis"` for a chain's first.

A verifier given records (already verified as above) and anchors checks that each anchor is unedited and signed by
a key it was given; that no two anchors name the same one before them, and every one named is there; that a chain's
first anchor starts at the chain's first record and each next one right after the last; that no record is under two
anchors; and that each window's
records are all there, in chain order, ending at `toReceipt`, with the anchor's root. It reports how many records
the anchors cover and how many they don't: records after a chain's newest anchor aren't covered.

Which key sealed a record is its type's to say (§3), and this check reads no types. So that an anchor's key is the
one that sealed its window's last record is checked where the records' type is known: for receipts, by `provo`'s
`verify(…, anchors=…)` (PRF §8.3). `check_anchors()` on its own takes any key it was given.

**Since an earlier check.** A verifier that checked records and anchors before may check only what came since: beside
the hash of the last record an anchor covered then (§4, Windows), it gives that anchor's `root`. An anchor that links
to a root given may come first, and its window starts right after a record given.

An **inclusion proof** (RFC 9162 §2.1.3) shows one record is in an anchored window: `{ receiptId, receiptHash,
anchorId, index, size, path }`, checked against the anchor's root with the record's `receiptHash` as the leaf.

An anchor signed with the chain's own key holds against everyone but that key's holder. It binds the holder once it
is published where it can't be replaced.

### 4.2 Keys, and a key replaced

A chain belongs to one **identity**, and an identity may replace its key. No record names a successor: the chain
carries on, and the next record is sealed with the new key and names it. A key that has expired or been destroyed
can sign nothing, so nothing is asked of it.

The verifier is told whose each key is, by how the keys are given:

- a key on its own is an identity of its own;
- a list of keys is one identity's, oldest first.

So `[a, b]` is two identities, and `[[a, b]]` is one whose key `a` was replaced by `b`. A key belongs to one
identity, at one place. Which keys are an identity's, and in what order, comes from outside the records: from
whoever registers the identity's keys.

Within a chain:

- every record is sealed by a key of the identity that sealed the chain's first record: another identity's key,
  however valid, appends nothing to it;
- the keys only go forward: once a record is sealed with a later key, no record after it is sealed with an earlier
  one. A replaced key that is stolen or kept appends nothing to a chain that has moved on. This is by place in the
  chain, never by a clock.

A chain may start under any of its identity's keys (one begun after a change starts under the new key). But
whoever kept a replaced key can still start a new chain under it, and no record can show that it was started after
the change. So a verifier refuses a chain whose newest record is sealed by a replaced key (a later key of its
identity is given), unless told to accept such chains, for chains it knows ended before the change. Two more things
close the gap where they apply: one chain for each identity (a second chain is refused), and anchors or
publications made before the change, which show which chains existed then. The anchors change key where the records
do (§4.1).

### 4.3 Publications

An anchor is signed with its chain's own key, so it holds against everyone but that key's holder. A **publication**
puts the newest anchors of many chains under one hash, and that hash is written to a public, append-only medium (a
public chain). From then on nobody, the key's holder included, can change any of those chains up to those anchors
without it showing.

- A chain's **entry** is `SHA-256("linkhash-publication-entry/1\n" ‖ anchorHash ‖ "\n" ‖ blind)`: `anchorHash` as its
  text, `blind` 32 random bytes made for this publication. The anchor's hash covers its root, its window and the
  root of the anchor before it, so the entry commits to the chain's whole history up to that anchor.
- Chains are grouped by **tenant**. A tenant's entries, its chains sorted by name, are the leaves of an RFC 9162
  Merkle tree (§2.1.1): its hash is the tenant root. The tenant roots, the tenants sorted by name, are the leaves of
  a second such tree: its hash is the **top hash**.
- What is written to the medium is 68 bytes: `"LHP1"`, the top hash, and the top hash of the publication before it
  (32 zero bytes for the first).

A chain's **proof** shows its anchor is under a top hash, and nothing of any other chain:

```json
{ "schemaVersion": "linkhash-publication-proof/1.0", "anchorId": "anch_…", "anchorHash": "sha256:…",
  "blind": "<64 hex>",
  "inTenant": { "index": 0, "size": 3, "path": ["<64 hex>", "…"] },
  "inAll":    { "index": 0, "size": 2, "path": ["<64 hex>"] },
  "top": "sha256:…" }
```

A verifier computes the entry from the anchor it has checked (§4.1) and the blind, the tenant root from `inTenant`
(RFC 9162 §2.1.3.2), and checks `inAll` shows that root under `top`. The blind keeps the hashes on the paths from
being recognized from one publication to the next.

Whoever makes publications gives a **publication record** for each, with one chain's proof in it:

```json
{ "schemaVersion": "linkhash-publication/1.0", "position": 1, "top": "sha256:…", "prevTop": "genesis",
  "medium": "eip155:8453", "from": "0x…", "transaction": "0x…", "nonce": 0,
  "publishedAt": "RFC 3339", "proof": { … } }
```

`position` counts from 1, and `prevTop` is the `top` of the record before it (`"genesis"` for the first). `medium`
names where it was written as CAIP-2 names chains, `from` the writer's address there, `transaction` and `nonce` the
write itself. `proof` is null for a chain that had no anchor yet. `publishedAt` is what the writer says: the time is
read from the medium. A verifier given records checks that their positions run on, each naming the one before, and
that each proof holds for an anchor it has checked; for records since an earlier check, the first's `prevTop` is
among the hashes given (`continue_from`).

That `top` was written, when, and by whom, is read from the medium: the verifier is given where each publication
was written and the writer's address there, which it must know from somewhere the writer can't quietly change. On a
chain whose accounts number their transactions (an EVM chain's nonce), a writer that uses an address for nothing
else can't withhold a publication: the chain says how many transactions the address has sent, and the verifier is
shown that many, numbered from 0 with none missing, each naming the top hash of the one before.

### 4.4 An anchor countersigned by a witness

An anchor is signed with its chain's own key. A **witness** (a vault, with an identity key of its own) may
countersign it: a statement, signed as every statement is (Ed25519 over the statement's canonical hash), kept with
the anchor in `countersignatures`, outside the anchor's hash (`anchorHash` is over the anchor without `anchorHash`,
`signature` and `countersignatures`).

```json
{ "statement": { "v": "vault-countersignature/1", "type": "vault.anchored", "by": "vault-1",
                 "keyFingerprint": "ed25519:…", "chain": "research", "position": 12,
                 "anchorId": "anch_…", "anchorHash": "sha256:…", "root": "sha256:…", "prevAnchorRoot": "sha256:…",
                 "count": 1284, "at": "RFC 3339" },
  "signature": "ed25519:…" }
```

A witness countersigns a chain's anchors in order, one at each position: an anchor it is asked for must name, in
`prevAnchorRoot`, the root of the last one it countersigned for that chain (`"genesis"` for the first). So a chain
rewritten after its anchors were witnessed can't have the rewritten anchors countersigned: the witness has signed
another at those positions already.

A verifier given the witnesses' keys checks each countersignature is one of theirs, of type `vault.anchored`, over
this anchor's `anchorHash`, and that the `anchorId`, `root` and `prevAnchorRoot` it states are the anchor's. Its
`count` isn't compared. Anyone can remove one and nobody can forge one, so it reports how many records
the countersigned anchors cover, to compare with what is expected.

A witness's key can be replaced, and may leak: given its key history (each key with `retiredAt`, `leakedFrom` or
`revokedAt` where it has one), a verifier holds each countersignature to the key that made it. A key may be given
once only, plain or in a history. A current key's countersignature holds; a revoked key's never. A retired or leaked
key's would hold only if a third party dated the anchor before the retirement or the leak, and nothing in an anchor
does: its `window.closedAt` is signed with the chain's own key, and the statement's `at` with the witness's. Whoever
holds both a chain's key and a leaked witness key could write an anchor dated before the leak and countersign it, so
a retired or leaked key's countersignature of an anchor is not counted: the anchor still holds, and a verifier reports
the countersignature as uncounted, with its anchor and the reason (the witness's key that signed it was retired, or
leaked, and nothing but the chain's key dates it before then). Anyone can remove a countersignature anyway, so leaving
it uncounted is as safe as refusing it, and a witness's routine key rotation leaves honest chains whole. A revoked
key's, one by a key not given, or one whose signature doesn't verify, fails the anchor.

## 5. The statement record: `linkhash-statement/1.0`

A **statement** is any JSON object that people sign. Its hash is `sha256:` and the SHA-256 of its canonical
form (§2 step 3); each person's signature is Ed25519 over the text of that hash, written `ed25519:<hex>`: the
same way a record is signed. People sign the statement, never its place in a chain, so a statement can be
signed first, by several people at different times, and sealed afterward.

A statement record seals one statement, with the signatures on it, into a ledger's chain:

```json
{ "schemaVersion": "linkhash-statement/1.0",
  "receiptId": "rcpt_019a8f3c5d2e7b1a8c4f6e9d0b2a7c31",
  "ledger": { "id": "group:research", "seq": 12,
              "keyFingerprint": "ed25519:…", "signer": "local" },
  "statement": { "v": "policy-trail/1", "type": "part.signed", "ledger": "group:research",
                 "nonce": "9f1c0e5a77b2d413", "createdAt": "2026-11-17T14:02:11.031Z",
                 "body": { "part": "finance", "version": 3, "bodyHash": "sha256:…" } },
  "statementHash": "sha256:…",
  "signatures": [ { "keyFingerprint": "ed25519:…", "signature": "ed25519:…" },
                  { "keyFingerprint": "ed25519:…", "signature": "ed25519:…" } ],
  "timestamps": { "createdAt": "2026-11-17T14:05:40.118Z" },
  "prevReceiptHash": "sha256:…", "receiptHash": "sha256:…", "signature": "ed25519:…" }
```

| Field | Meaning |
|---|---|
| `ledger.id` | The ledger this chain is: a non-empty string of the writer's choosing |
| `ledger.seq` | The statement's number in the ledger, from 1, rising by one |
| `ledger.keyFingerprint` | The key that sealed this record. A ledger's key may be replaced (§4.2) |
| `ledger.signer` | Where that key is held: `local` or `remote` |
| `statement` | The statement, exactly as it was signed |
| `statementHash` | The statement's hash |
| `signatures` | Who signed the statement: each a key's fingerprint and its signature over `statementHash`. At least one; no key twice |
| `timestamps.createdAt` | When the record was sealed |

**A signature on a statement** is a string, in one of two forms:

| Form | Made with | What is signed |
|---|---|---|
| `ed25519:<hex>` | An Ed25519 key the signer holds as bytes | The UTF-8 text of the statement's hash |
| `webauthn:<a>.<c>.<s>` | A passkey (a WebAuthn assertion), Ed25519 or ECDSA on P-256 | `a`: the authenticator data; `c`: the client data JSON the browser made; `s`: the device's signature over `a` followed by the SHA-256 of `c`. Each part is base64url without padding, in its one canonical spelling (no other characters, no stray bits at the end) |

A `webauthn` signature is the key's over the statement when `c` is an assertion (`type` `webauthn.get`) whose
`challenge` is the base64url of the UTF-8 text of the statement's hash, made by the site itself (`crossOrigin`
absent or `false`, not in another site's frame); `a` says the person was present and
verified (a fingerprint, a face or a PIN); and `s` verifies. A verifier that is told the sites people sign at
also checks that `c`'s `origin` is one of them and that `a` names that site.

A key's fingerprint is its kind and the SHA-256 of its public bytes: `ed25519:` over the raw 32 bytes, `p256:`
over the uncompressed point (65 bytes).

**Checks on one record**: every field above is present and of its kind, and there are no others;
`statementHash` is the statement's hash; each signature verifies against a public key the verifier was given
for that fingerprint.

**Checks on a chain**: from one statement record to the next, `ledger.id` doesn't change and `ledger.seq`
rises by exactly one; a statement record that is a chain's first record has `seq` 1. `ledger.keyFingerprint` changes
only to a later key of the ledger's (§4.2).

**What it does not say.** Whether the people who signed were the ones the statement needed is the rule of
whoever defines the statement, and is checked by reading the statements in order. The record proves that these
keys signed this statement, that the ledger's key recorded it at this place, and that nothing before it was
removed or changed.
