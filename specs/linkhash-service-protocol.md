# LinkHash Service Protocol — 1.0

**Status**: 1.0 · normative statements are marked MUST/SHOULD/MAY · every path is under `/v1`
**Depends on**: [PRF](provo-receipt-format.md) (receipts, decision tokens, countersignatures, canonical JSON),
[Linked records](linkhash-linked-records.md) §5 (statements)
**Audience**: anyone writing a client for a hosted policy engine or a hosted vault, in any language

> An agent's client speaks to two services. A **policy engine** decides each action and signs its verdict. A
> **vault** holds the paying keys and signs only what the engine approved. This document is the wire protocol
> between the client and both, precise enough to write a client from it alone.

LinkHash's hosted policy engine and vault aren't open yet. [Join the waitlist](https://www.linkhash.ai/#join) and we'll
notify you when they're ready.

The protocol is the same for every domain: an action is whatever a domain puts to the engine, and a capability is
what the action is done with. Payments are the domain this document's examples and §14.6 describe. The open Python
client implements it: its generic part is `linkhash.core.services` (in the `linkhash` package), and its payments part
is `linkhash.provo.services` (in `linkhash-provo`) (§16). Where this document says what "the client" does, it
describes that client. Where it says what "the engine" or "the vault" does, it describes the server
at the wire.

---

## 1. Parties and flow

| Party | Holds | Says |
|---|---|---|
| **Instance** | its own Ed25519 key (never sent), a short-lived JWT | each request, signed with its key |
| **Policy engine** | the group's policy, its own signing keys | a verdict on each action, as a signed decision token |
| **Vault** | the paying keys (wallets, card issuer, Stripe) and an identity key | an authorization, and countersignatures |

An **instance** is one running copy of an agent. An operator registers the agent at the engine and issues an
enrollment token for it. The instance makes its own key, enrolls once with the token, and from then on proves itself
with its key alone.

One payment, in order:

```
instance ──POST /v1/evaluate──────────▶ engine      verdict + decision token (allow, deny or ask)
instance ──POST /v1/authorize─────────▶ vault       the signature (or card, or token) + approved countersignature
instance ──POST /v1/check─────────────▶ vault       the signed payment, checked before it is sent
instance ── pays on the rail ─────────▶ seller
instance ──POST /v1/countersign───────▶ vault       settled countersignature, once the receipt is settled
```

An agent that keeps its own keys skips `/v1/authorize`: it signs the payment itself, then asks
`/v1/check` and `/v1/countersign` as above.

---

## 2. Conventions

| Thing | Written as |
|---|---|
| A public key | 32 raw Ed25519 bytes, lower-case hex (64 characters) |
| A key's fingerprint | `"ed25519:" + hex(SHA-256(raw 32-byte public key))` (PRF §2.1) |
| A hash | `"sha256:" + hex(SHA-256(bytes))` |
| A signature | `"ed25519:" + hex(64-byte Ed25519 signature)` |
| Canonical JSON | RFC 8785, as PRF §2 uses it |
| A time in a body | RFC 3339 in UTC with `Z`, e.g. `"2026-12-18T10:15:00.000Z"` |
| A time in a header or a token claim | whole seconds since 1970 (Unix time) |

**Signing text.** Wherever this document says "sign the text T", the signature is Ed25519 over the UTF-8 bytes of T.

**Statements.** What an instance says of itself (that it enrolls, that it replaces its key) is a statement, the same
object Linked records §5 seals:

```json
{ "v": "policy-trail/1", "type": "instance.enrolled", "ledger": "group:<group>",
  "nonce": "<16 hex characters>", "createdAt": "2026-12-18T10:15:00.000Z", "body": { … } }
```

It has exactly these six members. `nonce` is 8 random bytes in hex. Its **digest** is the hash of its canonical form,
`"sha256:<hex>"`. A key **signs a statement** by signing the text of its digest.

---

## 3. Transport

| Rule | What the client does |
|---|---|
| Scheme | HTTPS. Plain HTTP is allowed, with a warning logged, when the host is not this machine (`localhost`, `*.localhost`, a loopback address): the client checks the engine's address and each vault's alike. The warning names the scheme, host and port only. |
| Address | A full `https://` (or `http://`) URL with a host. A service's address (the engine's or a vault's) MUST NOT carry a user, password, query or fragment, not even an empty one; the client refuses one that does, and its error doesn't repeat the address. Logs and errors show an address only as `scheme://host:port`. A path in the address (an engine served under `/policy`, say) is put in front of every request's path, and is part of the path signed (§7): the client signs the path exactly as sent, and the server checks the path it received. |
| Body | A JSON object, UTF-8, `Content-Type: application/json` (sent on every request, GET included). The client does not canonicalize bodies: a signature covers the exact bytes sent. |
| Redirects | Never followed. A 3xx with a JSON body is read as that status; one without is no answer (Answer format, below). The request carries credentials, which another address must not be given. |
| Answer size | At most 4 MiB is read. A longer answer is dropped, and treated as no answer. |
| Answer format | JSON, read strictly: no member named twice in one object, arrays and objects nested no deeper than 128, no `NaN` or `Infinity`. An answer that isn't such JSON, with a status under 400, is treated as no answer. One with an error status (400 and up) is read as that status with no body. |
| Timeouts | 5 s per request by default, for the whole request: from connecting to the last byte of the answer. Each read is given only the time left, so an answer sent a byte at a time can't hold a request past it. A call the engine may hold for a person's answer is given longer (§11). |
| Connections | Kept open (HTTP/1.1 keep-alive) and reused, at most 16 per address. One idle for 60 s is closed. Proxies from the environment (`HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY`) are honored. |
| Sending again | Only when a reused connection fails before any byte of the answer arrived (the server had closed it). Then the request goes once more, on a new connection. Never after a timeout, never on a new connection, never once any of an answer arrived. |
| Credentials | Never logged. Only the method and the path without its query are ever logged; never a header or a body. |

"No answer" (unreachable, timed out, hung up, too long, unreadable) means nothing was decided. The client reports it
as **unavailable** (§13): ask again later, with the same idempotency key.

---

## 4. The instance key

The instance makes an Ed25519 key on first use and keeps it. The private key never leaves the instance. The engine
certifies the public key for a limited time; the instance replaces it before that ends (§8).

- One key is one instance. Each request's number is higher than the last; processes sharing a key MUST share one
  count (§7.2).
- A key replacement is two-phase. The client makes and stores the **next** key durably *before* it asks the engine,
  and makes it the current key only once the engine has taken it (§8).

The Python client's default store is one JSON file, readable by its owner only:

```json
{ "seed": "<64 hex: the 32-byte private seed>", "next": "<64 hex: only while a replacement is under way>" }
```

Any other store works (a KMS, say) if it signs with Ed25519 and gives the public key.

---

## 5. Enrollment

### 5.1 The enrollment token

```
linkhash-enrol.<group>.<agent>.<secret>
```

An operator issues it at the engine for one agent. It names the agent's group and the agent in the clear, so the
instance can state them. It may be good for one instance or several, and it expires. The instance reads it only when it
has to enroll; once enrolled, it never needs it again.

A client splits the token at its first three dots only. `<secret>` is opaque to the client and may itself contain
dots: it is sent as it is, never parsed. A client MUST refuse a token whose first part isn't `linkhash-enrol`, or
whose group, agent or secret is empty.

### 5.2 `POST /v1/enrol`

No credentials but the request itself. The body:

```json
{
  "statement": {
    "v": "policy-trail/1", "type": "instance.enrolled", "ledger": "group:research",
    "nonce": "<8 random bytes, hex>", "createdAt": "2026-12-18T10:15:00.000Z",
    "body": {
      "group": "research",
      "agent": "briefing-agent",
      "key": "<64 hex: the instance's public key>",
      "tokenHash": "sha256:<hex of SHA-256 of the token's UTF-8 bytes>"
    }
  },
  "signature": "ed25519:<the instance key's signature on the statement>",
  "token": "linkhash-enrol.research.briefing-agent.<secret>"
}
```

A refusal is one of:

| Status, code | What the client sent |
|---|---|
| 400 | A request not as above: the statement's members, `v`, `type` or body; a `tokenHash` that isn't the token's; a `group`, `agent` or `ledger` (`group:<group>`) that isn't the token's; or a `createdAt` more than 5 minutes ahead of the engine's clock |
| 403 | A statement not signed by `key` |
| 403, `not_enrolled` | A token that can't be used: unknown, used up, expired, or its agent revoked |
| 409 ("made too long ago: make it again") | A statement made more than 10 minutes ago |
| 409 | A key that is already an instance's |

On success, 200 and the instance's **identity** (§5.3), with its first JWT.

### 5.3 The identity answer

`POST /v1/enrol`, `POST /v1/instances/token` and `POST /v1/instances/rotate` all answer it:

```json
{
  "jwt": "<compact JWT>",
  "expiresAt": 1797590700,
  "policyId": "acme/research",
  "agent": "briefing-agent",
  "group": "research",
  "instanceFp": "ed25519:<hex>",
  "certifiedUntil": "2026-12-25T10:15:00.000Z"
}
```

| Field | Meaning |
|---|---|
| `jwt` | The instance's bearer credential for the engine (§6). Opaque to the client. |
| `expiresAt` | When the JWT ends, Unix seconds. |
| `policyId` | The id of the policy that decides this agent's actions: its group's. |
| `instanceFp` | The fingerprint of the key the engine certified. |
| `certifiedUntil` | When the key's certificate ends: the instance replaces its key before then (§8). |

The client MUST refuse an answer without a string `jwt`, a number `expiresAt` and a readable `certifiedUntil`.

---

## 6. The JWT and its renewal

The JWT is a compact EdDSA JWT signed by the engine's `instances` key (§10.4). The client treats it as opaque and
reads its lifetime from `expiresAt`. For reference, its claims are `iss`, `sub` (the instance's fingerprint),
`agent`, `group`, `org`, `policyId`, `aud`, `iat`, `exp`, `jti`.

The engine refuses a JWT whose `policyId` or agent is no longer the instance's (409, `stale_label`: the client renews
it). A JWT is good only at the engine that signed it, and every request it goes with is signed by the instance's key
as well (§7).

The client renews the JWT when fewer than 30 s are left of `expiresAt`, and when the engine turns a request away with
`jwt_invalid` or `stale_label` (§13): then it renews once and sends the request again.

Renewal proves the key. It needs no token and no JWT.

**`POST /v1/instances/challenge`**

```json
{ "instanceFp": "ed25519:<hex>" }
```

answers `{"challenge": "<a compact JWT>"}`, good for 120 s. A missing `instanceFp` is 400.

**`POST /v1/instances/token`**

```json
{ "challenge": "<the challenge, as given>", "signature": "ed25519:<the key's signature on the challenge's text>" }
```

answers the identity (§5.3). The engine refuses a challenge that isn't its own or has expired (401), an instance that
is revoked, replaced or no longer certified (403, `not_enrolled`), and a signature that isn't the key's over the
challenge (401).

---

## 7. Signing a request

### 7.1 To the engine

Every request to the engine but those of §5, §6, §8, `GET /v1/jwks` and the policy proof (§12) carries:

| Header | Value |
|---|---|
| `Authorization` | `Bearer <jwt>` |
| `X-Linkhash-Timestamp` | the client's time, Unix seconds |
| `X-Linkhash-Counter` | the request's number (§7.2) |
| `X-Linkhash-Signature` | `ed25519:<hex>`: the instance key's signature on the signing text below |

The signing text, version 2, joins six lines with `\n` (no trailing newline):

```
linkhash-request/2
<METHOD in upper case>
<path, with its query when it has one, exactly as sent: with the address's own path in front (§3)>
<the X-Linkhash-Timestamp value>
<the X-Linkhash-Counter value>
<hex of SHA-256 of the body's bytes; of the empty string when there is no body>
```

The client always sends version 2 to the engine.

**Clock skew.** A timestamp too far from the server's clock is 401, `bad_signature`: keep the client's clock
synchronized.

### 7.2 The counter

Each request's number is higher than the last; processes sharing a key MUST share one count. The client starts a
key's count at the time it is first used in the process, in microseconds since 1970, and adds one for each request.

### 7.3 To a vault

A vault doesn't know the instance's JWT. It knows the instance by the key the engine's token names. Each request to a
vault's `POST` endpoints carries:

| Header | Value |
|---|---|
| `X-Linkhash-Instance-Key` | the instance's public key, 64 hex |
| `X-Linkhash-Timestamp` | Unix seconds |
| `X-Linkhash-Signature` | `ed25519:<hex>` on the signing text below |

The signing text, version 1, five lines joined with `\n`, with no counter:

```
linkhash-request
<METHOD in upper case>
<path, exactly as sent, e.g. /v1/authorize, or /vault/v1/authorize under an address /vault>
<the X-Linkhash-Timestamp value>
<hex of SHA-256 of the body's bytes>
```

The key must be the one the token's `instanceFp` names, or the key that replaced it since (§8), which is the
instance's key now (403 otherwise); a timestamp too far from the vault's clock, or a wrong signature, is 401. A
payment the engine decided before the instance replaced its key goes on under its new key: its authorization and
check within the token's minute, its countersignature whenever it settles. The client checks a request's signature
against the key it names before sending it, and signs again if they differ: a key held in a key service by name may
be replaced between the two.

---

## 8. Replacing the key

The client replaces its key before its next request once less is left of `certifiedUntil` (§5.3) than the smaller
of 24 hours and half the certificate's length. It knows a certificate's length only when it was given that
certificate whole (by enrolling, or by replacing its key): the length is what was left of it then. A certificate it
has only renewed with (after a restart, say) has an unknown length, and is replaced once fewer than 24 hours are
left.

**`POST /v1/instances/rotate`**

```json
{
  "statement": {
    "v": "policy-trail/1", "type": "instance.rotated", "ledger": "group:research",
    "nonce": "<16 hex>", "createdAt": "2026-12-24T09:00:00.000Z",
    "body": { "instanceFp": "ed25519:<the current key's fingerprint>", "key": "<64 hex: the next key>" }
  },
  "signatures": {
    "current": "ed25519:<the current key's signature on the statement>",
    "next": "ed25519:<the next key's signature on the statement>"
  }
}
```

The statement rules of §5.2 apply (shape 400, age 409). The engine also refuses a current instance that isn't usable
(403, `not_enrolled`), a `ledger` that isn't the instance's group's (400), a signature missing from either key (403),
and a next key that is already an instance's (409). On success the answer is the identity (§5.3) for the new key, which
signs every request from then on.

**When the answer is lost.** The engine may have made the replacement while the client never heard (no answer, §3).
The client recovers at once, without waiting for a restart: it renews with its current key (§6); if the engine says
`not_enrolled`, it renews with the stored next key; if that works, the next key becomes the current one. Only if both
are `not_enrolled` does it enroll with the token (§5). Any other refusal is reported as it is, and the stored keys are
left untouched. The client does the same when it starts, and when a signed request is answered `not_enrolled` while
a next key is stored; then it sends that request once more.

---

## 9. `GET /v1/instances/me`

A signed request (§7.1). It answers who the engine takes the caller to be, for an integration to check itself:

```json
{ "instanceFp": "ed25519:<hex>", "agent": "briefing-agent", "group": "research", "org": "acme",
  "policyId": "acme/research" }
```

---

## 10. Deciding an action

### 10.1 `POST /v1/evaluate`

A signed request (§7.1). The body has exactly these four members:

```json
{
  "idempotencyKey": "order-7741",
  "capability": "research-wallet",
  "dryRun": false,
  "action": { "rail": "x402", "intent": { … }, "offer": { … } }
}
```

| Member | Rule |
|---|---|
| `idempotencyKey` | 1 to 256 characters. The same key and the same action is the same action, asked again. |
| `capability` | What the action is done with, as the engine names it. For payments, the instrument: its id (a string), or a wallet as `{"address", "network"}`. |
| `dryRun` | A boolean. `true` asks what the engine would decide, without counting it (a quote). |
| `action` | The action, as its domain defines it. For payments: `rail`, `intent` (an object) and `offer` (an object or `null`), as PRF names them. |

The client never names a policy or a domain. A body that names `domain`, or any member beyond the four, is 400,
`bad_request`.

**Asking again is safe.** While an approval is open, the same agent sending the same key and the same action gets the
same approval back (the same `decisionId`), with a fresh token. This is what a client does after a timeout. The
same key with a different action is refused (`deny`, reason `idempotency_key_reused`).

### 10.2 The answer

200, for every verdict:

```json
{
  "kind": "allow",
  "reasons": [],
  "decisionId": "dec_<id>",
  "policyMode": "enforce",
  "policyId": "acme/research",
  "policyVersion": 3,
  "token": "<compact decision token>",
  "validUntil": "2026-12-18T10:20:00.000Z"
}
```

| Field | Meaning |
|---|---|
| `kind` | `allow`, `deny` or `ask`. |
| `reasons` | Short codes. The engine's own: `stopped`, `no_policy`, `idempotency_key_reused`, `approval_refused`. Others are the policy's. |
| `policyMode` | `enforce`, or `shadow` while the group's policy is only being tried (nothing is counted). |
| `policyVersion` | The version of the policy that decided; `null` when there is none. |
| `token` | The signed decision token (§10.3), on every verdict, a refusal and an ask included. |
| `validUntil` | Until when an enforced, counted `allow` may be used; otherwise `null`. |
| `approval` | Only on an `ask` that isn't a dry run: `{"askId", "approvers", "count", "expiresAt"}` (§11). |
| `detail` | An object a group may enable; its contents aren't part of the protocol. |

A refusal by policy is a 200 with `kind: "deny"`, never an error. An error status means the integration is wrong or
the engine can't answer (§13), and nothing was decided.

### 10.3 Checking the decision token

The token is a compact JWS: `base64url(header).base64url(claims).base64url(signature)`, header
`{"alg": "EdDSA", "typ": "JWT"}`, Ed25519 over the ASCII of the first two parts (PRF §3.8). Its claims include:

| Claim | Meaning |
|---|---|
| `iss` | The fingerprint of the engine's `decisions` key that signed it |
| `decisionId`, `kind`, `policyMode` | As in the answer |
| `domain`, `capability`, `actionHash` | The action's domain, what it is done with, and its hash |
| `intentHash`, `instrument` | Payments' names for `actionHash` and `capability` |
| `agent`, `instanceFp`, `group`, `org`, `agentFp` | Who it was decided for (`agentFp`: the group's receipt key) |
| `policyId`, `policyVer`, `policyHash` | The policy that decided |
| `counted` | What an `allow` counts against the caps, `{"amount", "currency"}`; else `null` |
| `validUntil` | Unix seconds, on a counted `allow`; else `null` |
| `idempotencyKey` | The key it was asked under |
| `iat`, `exp`, `jti` | Issued, expires, its one-time id |

A client MUST check, before it acts on a verdict:

1. The signature, against the engine's **active** `decisions` key whose `kid` is the token's `iss` (§10.4).
2. These claims equal what was asked and answered: `decisionId`, `kind`, `policyMode` and `policyId` (the answer's);
   `policyVer` (the answer's `policyVersion`); `instanceFp` (its own key's fingerprint); `actionHash` (the hash of
   the action it sent, as its domain computes it); `domain` (when it knows the domain: `payments`).
3. For payments, `intentHash` is the hash of `{"intent", "offer"}` as PRF §3.8 defines it.
4. `exp` is a whole number, and `exp + 10` is not before now.

A token that fails any check is not the engine's verdict for this action. The client refuses it.

### 10.4 `GET /v1/jwks`

The engine's public keys, every one it has had, as RFC 8037 OKP keys:

```json
{ "keys": [
  { "kty": "OKP", "crv": "Ed25519", "x": "<base64url of the raw key>", "kid": "ed25519:<hex>",
    "use": "decisions", "status": "retired", "retiredAt": "2026-11-30T08:00:00.000Z",
    "leakedFrom": "2026-11-29T00:00:00.000Z" },
  { "kty": "OKP", "crv": "Ed25519", "x": "<base64url>", "kid": "ed25519:<hex>", "use": "decisions", "status": "active" },
  { "kty": "OKP", "crv": "Ed25519", "x": "<base64url>", "kid": "ed25519:<hex>", "use": "instances", "status": "active" }
] }
```

- `kid` is the key's fingerprint: what a token's `iss` names.
- `use`: `decisions` signs decision tokens; `instances` signs JWTs and challenges. Keys for other uses may appear. A
  client checks decision tokens only with keys whose `use` is `decisions`: a key of another use, or one that names
  no use, never checks one.
- `status`: `active` for the key that signs now, `retired` for one replaced. A retired key has `retiredAt`, and
  `leakedFrom` if it leaked. Each use's keys come oldest first, its active key last.
- Keys may carry other members. A client ignores them.

The engine answers anyone, and the client reads it unsigned, with no credentials: before it has enrolled, too. It keeps
the keys for 300 s, and reads them again at once when a token names a `kid` it doesn't hold (the engine replaced its
key). A fresh verdict is checked only with an active key. Whoever later checks receipts needs the whole history,
retired keys included: a retired key still checks a token issued before its retirement, and a leaked one none (PRF
§3.8).

---

## 11. Asks: waiting for a person

An `ask` verdict means a person must answer before the action can be approved. The answer carries
`approval: {"askId", "approvers", "count", "expiresAt"}`. A seller quoting the offer again meanwhile changes nothing.

**`GET /v1/agent/asks/{id}?wait=<seconds>`**

A signed request (§7.1); the query is part of the signed path. `{id}` is the ask's id, or the id of the decision that
was answered with it. The client sends only ids of 1 to 128 characters from `A-Z a-z 0-9 _ -`. `wait` is optional:
while the ask still waits, the engine holds the call up to that many seconds (60 at most), and answers the moment a
person does. The client omits `wait` when it is 0. A call with a `wait` is given the hold asked for plus the
client's own timeout (§3), and never more than 75 s, the longest hold plus 15 s.

```json
{ "askId": "ask_<id>", "state": "approved", "expiresAt": "2026-12-19T10:15:00.000Z" }
```

| `state` | Meaning | What the client does |
|---|---|---|
| `waiting` | Nobody has answered yet | Ask again later, or keep waiting |
| `approved` | A person approved | Send the same action to `/v1/evaluate` again: the engine decides it as approved then |
| `refused` | A person refused | Stop: the same action is refused until the ask would have run out |
| `lapsed` | Nobody answered in time, or an approval went unused in time | Try the action again: people are asked afresh |
| `used` | The approval was used by a later decision | Nothing more to do |

The answer is a notice, not a permission. Nothing is approved by reading it: the action is decided only when it is
sent again. An ask of another agent's is no ask to this one: 404, `no_such_ask`.

**Waiting with a deadline.** The client's loop: send `wait` = the seconds left (at most 60); a `waiting` answer that
came back within 1 s means the engine didn't hold the call, so pause 2 s (or what is left) before asking again; an
unavailable engine counts as `waiting`. It stops at the first other state, or when the time is up, and returns the
state then.

---

## 12. The policy proof

A vault may ask for a policy's proof (`policy_proof_needed`, §13.4).

**`GET /v1/policies/{group}/{version}/proof`** at the engine. No credentials. `{group}` and `{version}` are the
decision token's `group` and `policyVer`, each percent-encoded whole (a `/` in it included). It answers:

```json
{
  "statement": { "v": "policy-trail/1", "type": "policy.published", "ledger": "group:research",
                 "nonce": "<hex>", "createdAt": "…", "body": { "group": "research", "version": 3,
                 "policyHash": "sha256:<hex>", … } },
  "statementHash": "sha256:<hex>",
  "signatures": [ { "signature": "ed25519:<hex>", "key": "<64 hex>", … } ]
}
```

404 when there is no such published policy. The client sends this whole object as `policyProof` (§14.1), unchanged.
It names hashes only, never what the policy says.

No answer, 429 or a 5xx is unavailable (§13.2). Any other answer but a 200 with an object is a refusal: the vault's
request isn't sent again and nothing is paid, even by an agent that chose to pay while the vault is unreachable
(§14.5).

---

## 13. Errors

### 13.1 The envelope

Engine and vault answer an error the same way:

```json
{ "error": "the request's time is missing, or too far from the engine's", "code": "bad_signature" }
```

`error` is a sentence for a person. `code`, when present, is for a program. An answer may carry other members; a
client ignores those it doesn't know. A body the server can't parse into its expected shape (a non-object body to
§5, §6 or §8, a `wait` that isn't a number, a missing query parameter) may instead be answered 422 with a `detail`
member and no `code`.

### 13.2 What a client does

| Answer | Kind | Client action |
|---|---|---|
| No answer (§3), 429, any 5xx, or code `rate_limited` | **unavailable** | Nothing was decided. Ask again later, with the same idempotency key. |
| `jwt_invalid` or `stale_label` | **renew** | Renew the JWT (§6) and send the request once more. |
| `not_enrolled` on a signed request | **re-enroll** | If another holder replaced the key, renew with the key there is now. Otherwise the instance isn't usable: an operator issues a new token, and the instance enrolls with it when it is next started (§5). |
| Any other code, or a 4xx without one | **refuse** | The integration is wrong. Report it with its `code`, and fix the configuration. Don't retry. |
| 200 with `kind: "deny"` | a verdict | Not an error: the policy refused. |

### 13.3 The engine's codes

| Code | Status | Where | Means |
|---|---|---|---|
| `jwt_invalid` | 401 | signed requests | JWT missing, not this engine's, or expired |
| `stale_label` | 409 | signed requests | The JWT names a policy the group no longer has |
| `not_enrolled` | 403 | enroll, renew, rotate, signed requests | Token invalid; or key revoked, replaced or no longer certified |
| `bad_signature` | 401 | signed requests | Timestamp missing or off by more than the skew; counter not a whole number; signature wrong |
| `bad_request` | 400 | `/v1/evaluate` | Not a JSON object; unknown member; `domain` named; bad `idempotencyKey`, `dryRun` or `action` |
| `instrument_not_allowed` | 403 | `/v1/evaluate` | The group may not use that capability |
| `instrument_wrong_rail` | 400 | `/v1/evaluate` | The capability doesn't work on the action's rail |
| `domain_not_installed` | 409 | `/v1/evaluate` | The capability's domain isn't available to this organization |
| `no_such_ask` | 404 | `/v1/agent/asks/{id}` | Not an ask of this agent's |
| `rate_limited` | 429 | any | Too many requests: unavailable |
| *(none)* | 400, 401, 403, 404, 409 | §5, §6, §8, §12 | As listed in those sections |

Any 5xx: unavailable; the `code` is informational.

### 13.4 The vault's codes

| Code | Status | Where | Means | Client action |
|---|---|---|---|---|
| `policy_proof_needed` | 409 | all `POST` | The vault asks for the proof of the token's policy | Fetch it (§12) and send the same request once more, with `policyProof` |
| `countersign_mismatch` | 422 | `/v1/countersign` | The payment on the rail isn't the one approved | Mark the receipt (§14.5); don't ask again |
| `not_settled_yet` | 409 | `/v1/countersign` | The rail can't tell yet | Ask again later |
| `countersign_unsupported` | 422 | `/v1/countersign` | The vault doesn't countersign this rail's settlement | Mark the receipt `unsupported`; don't ask again |
| `receipt_unsigned`, `receipt_key_not_approved`, `receipt_signature_invalid` | 403 | `/v1/countersign` | The receipt isn't signed with a key the approval allows | Final: mark the receipt (§14.5), warn, don't ask again |
| `not_authorized_here` | 403, 409 | `/v1/check` | Not the payment this vault authorized for the approval | Don't send the payment |
| `stopped`, `revoked` | 403 | `/v1/authorize`, `/v1/check` | Stopped or revoked at the engine | Refuse |
| *(none)* | 400, 401, 403, 404, 409, 502 | any | 400: the request's shape; 401: the request's signature or time; 403: the vault refuses this request; 404: unknown instrument; 409: approval already used; 502: an upstream provider didn't answer. | Refuse, except as §14 says per endpoint |

On `/v1/check` and `/v1/countersign`, 429 or any 5xx is unavailable, whatever its `code`: nothing was refused. On
`/v1/authorize` and `/v1/read`, any status but 200 is a refusal.

---

## 14. The vault

The vault signs only what the engine approved for this instance, and decides itself whether to sign. A refusal is
reported by the codes in §13.4. Send a new authorization or check while the decision token is valid (§10.3). A voucher
under a channel's deposit, a countersign request and a read may come at any time, under the same token.

### 14.1 The request envelope

Every `POST` to the vault is signed (§7.3). `/v1/authorize`, `/v1/check` and `/v1/read` carry:

```json
{
  "kind": "x402-evm",
  "token": "<the engine's decision token for the allow, as given>",
  "intent": { … },
  "offer": { … },
  "policyProof": { … }
}
```

`kind` says what to authorize (§14.6). `intent` and `offer` are the payment's, exactly as the engine was asked.
`policyProof` is sent only after a `policy_proof_needed` answer. The rest depends on the endpoint and the kind.
`/v1/countersign` carries no `intent` or `offer`: its body is in §14.5, with `policyProof` added the same way.

### 14.2 `GET /v1/identity`

No credentials. The vault's id and its identity key, what its countersignatures are checked against:

```json
{ "vaultId": "vault-1", "key": "<64 hex: the vault's identity public key>", "next": null }
```

`next` is the key the vault is about to move to, published ahead (64 hex, or `null`). Other members may appear; a
client ignores them. An answer without a string `vaultId` and `key` is no answer. The client asks once, before it
first authorizes, checks or countersigns, and keeps the answer; it asks once more when a countersignature fails its checks (§14.7), since the
vault may have replaced its key.

### 14.3 `GET /v1/address?instrument=<id>&kind=<kind>[&network=<network>]`

No credentials. What the vault's key for an instrument is, publicly, for one kind. `kind` defaults to `x402-evm`.
`network` is sent only for `x402-tvm`, whose address depends on it.

| `kind` | Answer (besides `instrument` and `kind`) |
|---|---|
| `x402-evm`, `tempo` | `{"address": "0x…"}` |
| `x402-svm` | `{"address": "<base58>"}` |
| `x402-tvm` | `{"address", "publicKey": "<64 hex>", "walletId": <int>, "network"}` |
| `card` | `{"issuer": "stripe" \| "lithic", "holder": "<the issuer's cardholder id>"}` |
| `stripe-spt` | `{"paymentMethod": "pm_…"}` |

404 when the vault doesn't hold the instrument; 400 for a kind it doesn't authorize. The client keeps each answer.

### 14.4 `POST /v1/authorize`

Sign (or mint) what the engine approved. The envelope (§14.1) plus what to sign, by kind (§14.6). The answer:

```json
{
  "signature": "0x<hex>",
  "address": "0x…",
  "decisionId": "dec_<id>",
  "countersignature": { "statement": { … }, "signature": "ed25519:<hex>" }
}
```

What carries the authorization depends on the kind (§14.6). `countersignature` is the vault's **approved**
countersignature (§14.7). A vault that can't make it answers a 5xx, and nothing it signed: no approved
countersignature, no payment (§14.5). The same request may be sent again: it is the same use of the approval. A use under an earlier
approval (a channel's voucher) leaves the member out here: `/v1/check` answers with one.

Any status but 200 is a refusal: the client doesn't pay.

### 14.5 `POST /v1/check` and `POST /v1/countersign`

**`/v1/check`**: a payment already signed, before it is sent. The envelope plus what was signed, with its signature
(§14.6). It answers `{"countersignature": {…}, "decisionId"}` with the approved countersignature. **No approved
countersignature, no payment:** the client sends the payment only on a 200 that carries one.

| Answer | Client |
|---|---|
| 200 with `countersignature` | Keeps it on the receipt's decision (`vaultCountersignature`, PRF §3.8). Sends the payment. |
| 429 or any 5xx (whatever its `code`), or no answer | Unavailable. Doesn't send, unless the agent keeps its own keys and chose to pay while the vault is unreachable; then it sends, warns, and marks the decision `{"type": "vault.approved", "by", "unreachable": <why>}`. |
| Anything else, a refused policy proof (§12) included, or a countersignature that fails its checks (§14.7) | Not countersigned. Doesn't send, whatever the agent chose for an unreachable vault. |

**`/v1/countersign`**: once the receipt is settled. The body is `{"kind", "token", "receipt"}`, and `"resolves"` when
the receipt doesn't carry the approval itself (a receipt a resolve wrote; a channel's claim, under its deposit's
receipt). `receipt` and `resolves` are sent as sealed: without their `countersignatures`. The client asks only for a
receipt whose `outcome.status` is `settled` and which doesn't already carry this vault's settled word. It answers
`{"countersignature": {…}, "decisionId"}` with the **settled** countersignature.

| Answer | Client |
|---|---|
| 200 | Adds the countersignature to the receipt's `countersignatures` (outside its hash), in place of any earlier settled one from this vault. |
| `countersign_mismatch` | Adds the mark `{"type": "vault.settled", "by", "receiptHash", "mismatch": <the vault's reason>}`. |
| `countersign_unsupported` | Adds the mark `{"type": "vault.settled", "by", "receiptHash", "unsupported": <the vault's reason>}`. |
| `receipt_unsigned`, `receipt_key_not_approved`, `receipt_signature_invalid` | Final: the receipt isn't signed with a key the approval allows, and asking again won't change that. Logs a warning saying so, and adds the mark `{"type": "vault.settled", "by", "receiptHash", "mismatch": "<the vault's reason> (<code>)"}`. The receipt carries no settled countersignature. |
| `not_settled_yet`, unavailable (429 or any 5xx, whatever its `code`, or no answer), a countersignature that fails its checks (§14.7), or anything else | Adds nothing. Asks again later. |

A countersign request never fails the payment. Asked again for a receipt it countersigned, the vault gives the same
countersignature back.

### 14.6 Per rail

| `kind` | Rail | Sent to `/v1/authorize` | Answer carries | Sent to `/v1/check` |
|---|---|---|---|---|
| `x402-evm` | x402 exact on EVM; MPP's EVM method | `typedData` (below), primary type `TransferWithAuthorization` | `signature` (`0x`, 65 bytes), `address` | `typedData`, `signature` |
| `x402-evm` | x402 exact on EVM, by Permit2 | `typedData` (`PermitWitnessTransferFrom`), its `domain`'s `version` null or left out; then, when the SDK asks for one, `typedData` (EIP-2612's `Permit`), under the same token | `signature`, `address` | `typedData` (`PermitWitnessTransferFrom`), `signature` |
| `x402-evm` | x402 batch settlement: deposit | `typedData` (`ReceiveWithAuthorization`), `channelConfig`, `salt` | `signature`, `address` | `typedData`, `channelConfig`, `salt`, `signature` |
| `x402-evm` | x402 batch settlement: voucher | `typedData` (`Voucher`), under the deposit's token, intent and offer | `signature` | `typedData`, `signature` |
| `x402-svm` | x402 exact on Solana | `message`: the transaction message, base64 | `signature` (hex, 64 bytes, no `0x`), `address` | `message`, `signatures`: `{"<base58 signer>": "<hex>"}` |
| `x402-tvm` | x402 exact on TON | `settlement`: the settlement BOC, base64, its signature blank | `signature` (hex) | `settlement`, signed |
| `tempo` | MPP on Tempo: a charge, or a session's open or top-up | `transaction`: `0x` hex of the encoded transaction, its sender signature blank (`r=1, s=1, v=27`) | `signature` (`0x`), `address`; `channelId` for a session's deposit | `transaction`, signed |
| `tempo` | MPP session: voucher or close | `voucher`: `{"channelId", "cumulativeAmount": "<int>", "chainId": <int>, "escrow"?, "close"?: true}`, under the deposit's token | `signature` | `voucher`, `signature` |
| `stripe-spt` | UCP, ACP, MPP's Stripe method | `fields`: the token request (below) | `token` (`spt_…`) | `fields`, `reference`: the token |
| `card` | Card issuing (Stripe Issuing, Lithic) | `card`: `{"minor": <int>, "currency": "usd", "categories": [...] \| null}`; `predefined`: a card id, for an instrument that is one predefined card | `card` (below), `number`, `cvc` (not for a predefined card) | `card`, `reference`: the card's id; `predefined` if sent |

**`typedData`** is EIP-712 as JSON: `{"domain": {"name", "version", "chainId", "verifyingContract"}, "primaryType",
"message"}`. Integers in `message` are decimal strings and bytes are `0x` hex. For a voucher, `message` is
`{"channelId", "maxClaimableAmount"}` and `domain` is the batch-settlement contract's.

**`channelConfig`** is `{"payer", "payerAuthorizer", "receiver", "receiverAuthorizer", "token", "withdrawDelay",
"salt"}`, and `salt` beside it is the deposit's random number.

**Channels.** Send each voucher, and a channel's close, under the deposit's token, intent and offer. A client in
another process learns the deposit's approval from its receipt.

**`fields`** (Stripe) is the shared payment token's request: `{"payment_method": "pm_…", "seller_details":
{"network_business_profile": "<profile>"}, "usage_limits": {"currency": "usd", "max_amount": <minor units>,
"expires_at": <Unix seconds, the token's validUntil at the latest, rounded up to the whole minute>}, "shared_metadata": {…}}`.

**`card`** in an answer: `{"id", "last4", "exp_month", "exp_year", "active", "state", "currency", "limit_minor",
"categories", "holder", "merchant_locked", "single_use", "narrowed"}`. The number and CVC come only in the answer to
`/v1/authorize`. A client MUST NOT log them.

**`POST /v1/read`** (cards only): what the agent reads of the card an approval minted, under that approval's token.
The envelope plus `read`, one of:

| `read` | Also sent | Answer |
|---|---|---|
| `card` | — | `{"card": {…}}` |
| `charges` | `since`: Unix seconds or `null` | `{"charges": [ {…}, … ]}` |
| `charge` | `charge`: the charge's id | `{"charge": {…}}`; 404 if it isn't on this card |
| `close` | — | `{"closed": true}` |
| `refunds` | `settled`: the settled receipt; `receipts`: later receipts | `{"refunds": [["<id>", <minor>], …]}` |
| `disputes` | `settled`: the settled receipt | `{"disputes": [["<id>", "<status>", <minor or null>], …]}` |

A charge is `{"id", "created", "approved", "state", "issuer_status", "decline_reason", "decline_code",
"captured_minor", "capture_ids", "currency", "merchant_name", "merchant_category", "merchant_network_id"}`. 404 when the
vault made nothing for the approval; 502 when the issuer didn't answer.

**Countersigning, by rail.** The client asks `/v1/countersign` for every settled payment a vault authorized or
checked, with the kind its receipt's rail gives: x402 by its network's family (`eip155` → `x402-evm`, `solana` →
`x402-svm`, `tvm` → `x402-tvm`), `card`, `ucp` or `acp` → `stripe-spt`, and MPP by its method (the receipt's
`railDetail.method`, else its offer's network's family): `tempo` → `tempo`, `evm` → `x402-evm`, `stripe` →
`stripe-spt`. A Stripe token, under any rail, is answered `countersign_unsupported`, and the client marks its receipt
`unsupported` with the vault's reason. A receipt with no kind (a rail no vault took part in) is not sent.

### 14.7 Countersignatures

Each is `{"statement", "signature"}`. The signature is the vault's identity key's, on the statement's digest (§2), and
the statement names the key (`keyFingerprint`) inside what is signed:

```json
{
  "statement": {
    "v": "vault-countersignature/1",
    "type": "vault.approved",
    "by": "vault-1",
    "decisionId": "dec_<id>",
    "actionHash": "sha256:<hex>",
    "domain": "payments",
    "capability": "research-wallet",
    "policyHash": "sha256:<hex>",
    "issuer": "ed25519:<the decision token's iss>",
    "authorized": "<hex digest of what the vault authorized>",
    "at": "2026-12-18T10:15:01.000Z",
    "keyFingerprint": "ed25519:<the vault's identity key>"
  },
  "signature": "ed25519:<hex>"
}
```

| `type` | When | Beyond the common members |
|---|---|---|
| `vault.approved` | With each authorization or check | `authorized` |
| `vault.settled` | Once the payment is settled as approved | `receiptHash`, `settled`: `{"amount", "unit"}`, `payment`: the payment as settled on the rail |

An approved countersignature goes on the receipt's decision; a settled one in the receipt's `countersignatures`.
How a verifier checks them, and how a vault's replaced or leaked key is treated, is PRF §2.1 and §3.8.

**What the client checks.** A client MUST check each countersignature a vault answers with before it keeps it or
acts on it:

1. The signature, on the statement's digest, against the vault's identity key (§14.2), which `keyFingerprint` names.
2. Its `type` is the one asked for: `vault.approved` from `/v1/authorize` and `/v1/check`, `vault.settled` from
   `/v1/countersign`.
3. Its `decisionId` and `actionHash` are the decision token's; a settled one's `receiptHash` is the receipt's.
4. Its `by` equals the identity's `vaultId`.

One that fails is checked once more against the identity asked again (§14.2). One that still fails is not the vault's
word: from `/v1/authorize` the authorization is refused, from `/v1/check` nothing is sent, and from `/v1/countersign`
nothing is added.

---

## 15. Versioning

| What | Version | Rule |
|---|---|---|
| Paths | `/v1` | A change a `/v1` client can't read gets a new prefix. Members may be added within `/v1`. |
| Unknown members | — | A client MUST ignore members it doesn't know, in answers, token claims and JWKS entries. |
| Unknown codes | — | A client reads an unknown error code by its status: 429 or 5xx is unavailable; anything else is a refusal. |
| Statements | `policy-trail/1` | The engine refuses any other `v` (400). |
| Request signing | `linkhash-request` (no counter), `linkhash-request/2` (with a counter) | The client sends `linkhash-request/2` to the engine and `linkhash-request` to a vault. A new form gets a new first line. |
| Enrollment tokens | `linkhash-enrol` | A token with another prefix is not one. |
| Countersignatures | `vault-countersignature/1` | Named in each statement's `v`. |
| Decision tokens | header `{"alg": "EdDSA", "typ": "JWT"}` | PRF §3.8. |

---

## 16. The reference client

The open Python client implements this protocol in two parts. Its generic part is `linkhash.core.services`, in the core
library `linkhash`; the names below written `protocol.…` are in `linkhash.core.services.protocol`:

| Part | Implements |
|---|---|
| `Instance`, `KeyFile`, `InstanceKey`, `InstanceKeys` | §4 to §9: the key, enrollment, renewal, signing, the counter, rotation |
| `protocol.Engine`, `protocol.EngineConnection` | §10: `/v1/evaluate`, the decision token's checks, `/v1/jwks` |
| `protocol.asked`, `protocol.wait_for_answer`, `protocol.PATIENT_SECONDS` | §11 |
| `protocol.RemoteVault`, `protocol.NotCountersigned`, `protocol.OutcomeMismatch`, `protocol.OutcomeNotSettledYet`, `protocol.OutcomeUncheckable`, `protocol.ReceiptNotApproved` | §12 and §14: the vault's endpoints, the policy proof, the vault's answers on countersigning |
| `protocol.http_sender`, `protocol.HttpSender`, `protocol.Send` | §3 |
| `protocol.answered` | §13.2: an engine's answer to a signed request, read into its error |
| `protocol.statement`, `protocol.digest`, `protocol.sign`, `protocol.sign_text`, `protocol.public_hex` | §2: statements and signatures |

`linkhash.core.services` is the stable part; `linkhash.core.services.protocol` carries no promise that it stays the
same. The payments part, `linkhash.provo.services` (in `linkhash-provo`), holds what knows a payment rail:
`RemoteEngine` and `Verdict` (§10, for payments) and `RemotePolicy`, which `linkhash.provo.policy(url=…)` makes; and
helpers for domain libraries and rail readers: `iso_decimals`, `resolving_receipt`, `json_rpc` and its `RpcError`.
Like `protocol`, it carries no stability promise.
