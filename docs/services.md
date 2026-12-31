# With LinkHash's services

Provo, this library, is open source and complete on its own. It pays on every rail, makes signed, linked receipts, applies your own limits, and checks any receipts given to it.

The library is also built to work with three hosted services of LinkHash's. **They're in early access**, with a small number of design partners. Without access, you use the library alone. [Join the waitlist](https://www.linkhash.ai/#join) to ask for access. They are proprietary and not in this repository. This page says what each adds, and what you have without it.

| Service | What it is | The library's side of it |
|---|---|---|
| **Policy engine** | One policy for each group of agents, written and signed by the group's people. It decides every payment outside the agent | `policy(url=…)` ([Your own limits](limits.md#a-policy-engine-decides-policyurl)) |
| **Payments vault** | Holds the payment keys away from the agent, signs only what the engine approved, and countersigns each payment before it is sent, and again once settled where the rail lets it. It can also only countersign, for an agent that keeps its own keys | `vault(url=…, policy=…, instrument=…)` ([In production](production.md#your-keys-and-where-they-should-live)) |
| **Pay API, and its ledger** | Pays for a whole group of agents, so the agent holds no payment key and writes no receipt. Its ledger keeps the group's receipts, anchors them, and publishes the anchors to a public chain | None: the agent calls the pay API through a client LinkHash provides with the service, which isn't part of this library, and pays nothing itself |

**Open or hosted, in one line.** The open library keeps the rules and the keys in the agent's process, which catches an honest mistake. The hosted services hold the keys and make the decisions outside the agent, where the agent can't bypass them.

## Local or remote, part by part

Each part of a payment runs either in your agent's process or in a service. There are four parts: who pays and keeps the receipts, who decides, who authorizes a signature, and where the key is held. In each column of the picture, you choose the local box or the remote one.

![What runs in your process, and what a service does instead: for paying, deciding, authorizing and holding keys](images/local-or-remote.svg)

- **A URL is enough for the policy engine and the vault.** Moving to them takes their URL and an enrollment token from LinkHash, with nothing more to install: `provo.policy(url=…, enrollment_token=…, instance_key=…, instrument=…)`, then `provo.vault(url=…, policy=…, instrument=…)` or `provo.vault(countersign_url=…, policy=…)`. The library speaks to them over an open protocol ([the protocol](../specs/linkhash-service-protocol.md)).
- **The columns aren't fully independent.** A vault needs `policy(url=…)`: it signs only what the policy engine approved. The pay API always uses the policy engine and the vault.
- **Your own keys can still be checked.** An agent that keeps its own keys for x402 and for MPP on Tempo can have the vault check each payment before it is sent and countersign it once settled (`vault(countersign_url=…, policy=…)`). That is the dashed arrow from your keys to the vault.

## What each one adds

**The library alone.** Your `policy()` decides in the agent's own process, with the agent's own key. This is right for an agent you trust.

- You get limits on every rail, and receipts that anyone with your public key can check.
- You get anchors when you call `provo.anchor()`, and the checks for publications and countersignatures.
- You don't get protection against an agent that misbehaves. The policy, its counts and the keys are all in the process being governed.
- Each process counts for itself, and the receipts are the agent's own word.

**With the policy engine.** The engine decides outside the agent and signs every verdict.

- One policy and one count for every instance of every agent in a group.
- Richer rules than the library's four limits.
- A signed record of every verdict, and stops that take effect at once.
- A person's approval, where the policy asks for one, before the payment goes through.
- The receipts are still the agent's. The engine's signed verdicts are what you can rely on.

**With the payments vault.** The payment keys leave the agent.

- The vault signs only what the engine approved, from the approved instrument.
- The vault countersigns each payment before it is sent, and again as it settled where the rail lets it, so a receipt carries a second party's word about the payment. Anyone can check that word with the vault's public key.

**Through the pay API.** The agent holds only a key to sign its requests.

- The pay API writes the group's receipts in one ledger, where a receipt can't be removed or changed.
- The ledger anchors the receipts on a schedule.
- It publishes the anchors to a public chain of your choosing, so that nobody, LinkHash included, can rewrite the history unseen ([Publications](your-chain.md#publications-so-nobody-you-included-can-rewrite-it)).
- It keeps personal data, such as an AP2 mandate, beside the receipts and out of them. Only people allowed to see it can, and it can be erased. Without it, a receipt that carries a mandate carries it for good.
- Whoever checks your receipts can get the right keys, and the address the publications come from, from the service.

LinkHash recommends the pay API for agents whose payments others will rely on.

### Paying by Permit2 from a vault

Some tokens, Mezo's mUSD among them, move only through Permit2, a contract the wallet must first give an allowance. With a wallet the vault holds, on x402's `exact` scheme:

- **The x402 SDK does what it does for any wallet.** It reads the chain, and asks the wallet to sign what the payment needs. Each signature is asked of the vault, under the payment's approval.
- **The offer says so.** `offer.transferMethod` is `permit2`, on the receipt and for your policies.
- **It needs the network's `rpc_url`, and a seller that declares x402's EIP-2612 gas sponsoring extension.** Without either, the SDK signs no allowance, and the seller's facilitator refuses the payment unless the wallet has given one before.

## Checking receipts doesn't need the services

The formats are open, so anyone can check what the services make. The receipt, the anchor, the publication record and its proof, and the countersignatures are all specified in this repository ([the receipt format](../specs/provo-receipt-format.md), [linked records](../specs/linkhash-linked-records.md)). The library checks each one.

What is LinkHash's is making them on a schedule and keeping them: the ledger itself.

Whoever checks your receipts uses this library alone, offline. They run `provo verify` with the public keys, and with the anchors and publications if you have them ([Checking receipts](your-chain.md#checking-receipts)). Two optional checks ask a public chain: whether a publication was really written, and whether each payment moved. The services make better receipts, but they are never needed to check them.
