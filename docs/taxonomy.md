# The taxonomy: tiers, records, keys and where it runs

This page names the parts and says how they relate. It is the map for the rest of the guide:

- [How it works](concepts.md) describes the receipt itself.
- [Your chain](your-chain.md) describes the checks.
- The [receipt format](../specs/provo-receipt-format.md), PRF §8, has the rules.

## Assurance tiers: what a set of receipts proves

A tier is what someone holding only your receipts and your public keys can prove. The tiers are complementary, not a ladder: each proves something the others don't. Provo always writes tiers 1 and 3. Tiers 2 and 4 are added beside the receipts, by whoever keeps them.

| Tier | Name | What it proves | What it can't | In Provo |
|---|---|---|---|---|
| 1 | **Signed** | Each receipt is unedited, and was signed by your receipt key | That none is missing | Every receipt. Check one on its own: `verify(…, links=False)`, `provo verify --each` |
| 2 | **Anchored** | No receipt was removed from, or changed in, a window an anchor closes, the newest included | Anything about receipts made since the newest anchor. Against the key's own holder, nothing, until the anchor is published where it can't be replaced | You call `provo.anchor()` when you choose, and keep the anchors: `verify(…, anchors=…)`, `provo verify --anchors` |
| 3 | **Linked** | Each receipt names the one before it: an edit, a forgery, a receipt removed from the middle, a fork and a duplicate all show, offline | Receipts removed from the end (that takes anchors), and a whole second history unless you ask for one (`one_chain_per_key=True`) | Every receipt. `verify()` is this tier's check |
| 4 | **Witnessed** | A party other than the signer saw the history, so the signer can't rewrite it unseen | It is as strong as the witness | The library checks two parts of it, and writes neither. An anchor published to a public, append-only chain binds the signer too: a service publishes, and you check its publication records with `verify(…, anchors=…, publications=…)` and `provo.check_written()` (`provo verify --anchors --publications --publisher --publications-node`). A vault may countersign each anchor: `verify(…, anchors=…, vaults=…)` checks each one, and `Report.witnessed` counts the receipts under them (`provo verify --anchors --vault-key`). No witness numbers each receipt, and no receipt declares `witnessed` |

- **Every receipt Provo writes is signed and linked**, tiers 1 and 3. There is no way to write a receipt that is signed but not linked. `pay()` is always given the receipt before it (`prev_hash`) or a store.
- **Anchors are added beside the receipts**, by whoever keeps them. Provo keeps no receipts, so it never anchors by itself.
- **Publications are checked, not written.** A service publishes the anchors. The library checks its records against your anchors and against the public chain ([Publications](your-chain.md#publications-so-nobody-you-included-can-rewrite-it)).
- **An anchor's countersignature is checked, not written.** A vault signs it, for a service that keeps your receipts. The library checks it against the vault's key ([Anchors](your-chain.md#anchors-so-the-newest-receipts-cant-be-removed-unseen)).
- **A receipt declares its tier** in `assurance` (PRF §8.6). Provo writes `["linked"]`. `verify` reports how many receipts declare each tier, and a chain's tier may only go up.

## Records: what is signed, and by which key

| Record | What it is | Signed with | Where it is kept |
|---|---|---|---|
| **Receipt** | One payment attempt: who, how much, the verdict, the outcome | The receipt key | By you, in order |
| **Decision token** | A policy's verdict on one payment, carried in the receipt's `verdict` | A local policy: the receipt key. A policy service: its own key (`policy_service_keys=`) | Inside the receipt |
| **Countersignature** | A vault's statement that it approved, or saw settle, exactly this payment | The vault's identity key (`vaults=`); it names the key | The approved one inside the receipt; the settled one beside it, outside its hash |
| **Anchor** | A window of receipts under one Merkle root, linked to the anchor before it | The key that signed the window's last receipt | Beside the receipts |
| **Anchor countersignature** | A vault's statement that it saw this anchor, right after the one before | The vault's identity key (`vaults=`) | Beside the anchor, outside its hash |
| **Publication** | The newest anchors of many chains under one top hash, written to a public chain with the top hash before it. You are given a publication record for each: where it was written, and your chain's proof | Nothing: the transaction is the publisher's, from an address it uses for nothing else | Written by a service, not the library. On the public chain; the records beside the anchors |
| **Publication proof** | Shows one chain's anchor is under a publication's top hash, and nothing of any other chain | Nothing: it is checked against the anchor and the top hash | Inside the chain's publication record |
| **Inclusion proof** | Shows one receipt is in an anchored window, without the others | Nothing: it is checked against an anchor | Made when asked for (`prove_inclusion`) |

Everything signed names the key that signed it, by fingerprint. A reader is never left to try keys.

## Keys: who holds what

| Key | Signs | Held by | A reader gets its public half from |
|---|---|---|---|
| **Receipt key** | Receipts, anchors, a local policy's tokens | You (a seed, KMS or an HSM); a pay service, when it makes the receipts | You (`signer.public_key()`), or the service that keeps the list |
| **Payer key** | The payment itself, on its rail | You (a wallet of yours, or a key your config names or your KMS holds), or a vault | The rail (it is the paying address) |
| **Policy service's key** | Its decision tokens | The policy service | The policy service |
| **Vault's identity key** | Its countersignatures, of payments and of anchors | The vault | The vault, which gives it to anyone who asks |

- **Identity.** A chain belongs to one identity: one agent, or one group of agents that share a ledger. An identity may replace its key. The chain carries on, and the reader is given the identity's keys in order, oldest first ([A rotated key](your-chain.md#many-instances-and-a-rotated-key)).
- **`verify` is handed its keys.** It fetches none, because the keys are what the check trusts.

## Where it runs: who decides, and who holds the keys

| | Who decides a payment | Who holds the payer key | Who makes the receipts | What the receipts rest on |
|---|---|---|---|---|
| **The library alone** | Your `policy()`, in the agent's process | The agent | The agent | The agent's own word: right for an agent you trust |
| **With a policy service** | The service, outside the agent | The agent | The agent | The service's signed verdicts; the receipts are still the agent's word |
| **With a vault** | The service | The vault, which signs only what was approved; or the agent, with the vault checking each payment before it is sent | The agent | The verdicts, and the vault's countersignatures |
| **Through a pay service** | The service | The vault | The pay service, for a whole group | Nothing of the agent's: it holds no payment key and writes no receipt |

The library does the first row by itself. The others need services. LinkHash's hosted policy engine, vault and pay API, which aren't open yet, are one such set ([With LinkHash's services](services.md)). [Join the waitlist](https://www.linkhash.ai/#join) and we'll notify you when they're ready.

## The words, in one place

| Word | Means |
|---|---|
| **Receipt**, **chain**, **outcome**, **rail**, **payment**, **policy**, **mandate** | [Words this guide uses](concepts.md#words-this-guide-uses) |
| **Fingerprint** | A key's short name: `ed25519:` and the SHA-256 of the public key |
| **Link** | A receipt's `prevReceiptHash`: the hash of the receipt before it, `"genesis"` for the first |
| **Anchor**, **window**, **root** | An anchor closes a window (the receipts since the last anchor) under one root (a Merkle root over their hashes) |
| **Gap**, **fork** | A receipt whose previous one is missing; two receipts that name the same previous one |
| **Unanchored** | Receipts made since a chain's newest anchor: what no anchor says anything about yet |
| **Publication**, **top hash**, **medium** | A publication puts many chains' newest anchors under one top hash, written to a medium: a public chain, named as CAIP-2 does (`eip155:84532`) |
| **Published**, **unpublished** | Receipts under a chain's newest published anchor, or an anchor before it; and the rest |
| **Witnessed** | Receipts under anchors a vault countersigned |
| **Identity** | Whose chain it is: one agent or group, with one key at a time |
| **Tier** | One of the four above. Where the services run is the table before this one |
