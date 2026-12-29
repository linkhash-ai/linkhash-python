# Provo developer guide

Provo turns each agent payment into **one signed receipt, linked to the previous one**. You call `provo.pay()`, and the rail's own SDK or client pays, as it does today. Provo watches through the SDK's hooks and hands back the receipt.

Anyone with your public key can check your receipts. Change or forge one, or drop one before the newest, and the check fails at that receipt. [What Provo keeps, and what's yours](concepts.md#what-provo-keeps-and-whats-yours) says what it can't catch.

A rail is one way an agent can pay. Provo pays on five:

| Rail | What it is |
|---|---|
| x402 | HTTP 402 payments. The seller answers 402 with its price, and the agent pays it in a token, on-chain (EVM, Solana, TON) |
| MPP | The Machine Payments Protocol. The same 402 pattern, paid on the Tempo chain |
| ACP | The Agentic Commerce Protocol. A merchant's checkout, paid with your payment provider's delegated token or a Stripe shared payment token |
| UCP | The Universal Commerce Protocol. A business's checkout, over REST or MCP |
| Cards | A virtual card the agent pays with, through Stripe Issuing or Lithic |

**Provo keeps nothing.** You keep the receipts, and you pass the newest one's hash into the next payment ([Managing your chain](your-chain.md#managing-your-chain)).

**Provo is open source and works on its own.** Provo is also built to work with three proprietary hosted services of LinkHash's, which aren't open yet:

- a policy engine, which decides every agent's payments outside the agent, signs each decision, and can ask a person first;
- a payments vault, which holds the payment keys away from the agent and countersigns each payment;
- a pay API, which pays for a whole group of agents, with a ledger that keeps, anchors and publishes their receipts.

None of them is needed to pay or to check receipts. [Join the waitlist](https://www.linkhash.ai/#join) and we'll notify you when they're ready.

The library reaches the policy engine and the vault by their address alone, with nothing more to install. [With LinkHash's services](services.md) says what each adds, and what you have without it. Checking receipts never needs them.

## Where to start

**New here? Start with [Getting started](getting-started.md).** It gets you a first receipt, checked, in about five minutes, with no wallet ([Quickstart in 5 minutes](getting-started.md#quickstart-in-5-minutes)). Then it covers one config, one call that pays, your limits and your receipts, all on x402.

Then the rest, when you need it:

- **[How it works](concepts.md):** the building blocks, what a receipt says, and the words the guide uses.
- **[With LinkHash's services](services.md):** what the hosted policy engine, payments vault and pay API add to the library, and what you have without them.
- **[The taxonomy](taxonomy.md):** the four assurance tiers and what each proves, the records and which key signs each, who holds which key, and where it all runs.
- **[The rails](rails/README.md):** what every rail shares, then a page for each rail.
  - [x402](rails/x402.md) covers paying with your own client, lost replies, and other networks.
  - [MPP](rails/mpp.md), [ACP](rails/acp.md), [UCP](rails/ucp.md) and [cards](rails/cards.md) have a page each.
  - [Every rail at once](every-rail.md) is a tested program that puts all five rails in one chain.
  - [Payment channels](channels.md) pay many requests from one deposit.
- **[Your chain](your-chain.md):** checking receipts, keeping your chain whole, [anchors](your-chain.md#anchors-so-the-newest-receipts-cant-be-removed-unseen), [publications](your-chain.md#publications-so-nobody-you-included-can-rewrite-it), and money that came back.
- **[Your own limits](limits.md):** a `policy()` caps what the agent pays, on every rail, each limit in one currency.
  - Give it once, where your rails are set up or attached (`setup(policy=…)`, `attach(policy=…)`). It decides every payment made through them.
  - [What a local policy can't guarantee](limits.md#what-a-local-policy-cant-guarantee) explains its limits while the keys are in the agent's process.
  - With LinkHash's policy engine, which isn't open yet, the policy is the one the engine holds for your agent's group, made from its address: [`policy(url=…)`](limits.md#a-policy-engine-decides-policyurl).
- **[AP2 mandates](mandates.md):** the user's signed limits on what the agent may spend, under the Agent Payments Protocol. They decide only the UCP checkouts that carry them, after your policy. Everywhere else, your policy decides alone.
- **[A merchant your agent finds](found-merchants.md):** paying a seller nobody set up in advance.
- **[In production](production.md):** your keys, many instances, and connections to sellers.
- **[Reference](reference.md):** every config field and call, the specs, and the SDK versions Provo is tested against.
- **[When something goes wrong](troubleshooting.md):** errors, what to do, and the pitfalls of the SDKs and nodes.
- **[Contributing](contributing.md):** the tests, [testnet wallets](testnets.md), [adding a rail](adding-a-rail.md), and the repository.
