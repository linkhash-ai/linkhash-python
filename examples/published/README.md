# A published chain, made up

What a publishing service gives one chain of receipts. Everything here is made up, so that it can be checked
without a chain: the wallets, the publisher's address and the transactions are on no chain, and the receipt key was
made for this example and thrown away.

| File | What it is |
|---|---|
| `receipts.jsonl` | Six receipts, linked |
| `anchors.jsonl` | The three anchors that close them, each signed with the receipt key |
| `publications.jsonl` | Two publication records, each with this chain's proof (`linkhash-publication/1.0`) |
| `agent.pub` | The receipt key's public half |

The records name Base Sepolia (`eip155:84532`) and a publisher, `0x3333333333333333333333333333333333333333`, but nothing
was written there.

Check them: [Publications](../../docs/your-chain.md#publications-so-nobody-you-included-can-rewrite-it) in the guide.

```bash
provo verify receipts.jsonl --receipt-signer-key agent.pub --one-chain-per-key \
    --anchors anchors.jsonl --publications publications.jsonl
```

With records a service really wrote, add `--publisher` and `--publications-node` to check them against the chain.
