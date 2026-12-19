# Quickstart: a first signed receipt

An agent pays for one API call with x402 and gets a signed receipt for it. The seller is local
(`seller.py`): it asks for 0.01 USDC on Base Sepolia the way a real x402 seller does, but settles nothing, so
you need no wallet, funds or account. `provo.json` is the agent's config, and `first_receipt.py` makes its keys,
pays, and appends each receipt to `receipts.jsonl`, linked to the one before it.

You need Python 3.12 or later and [uv](https://docs.astral.sh/uv/getting-started/installation/). From this folder:

```bash
uv run python first_receipt.py                                       # pay once: prints the forecast and the receipt
uv run python first_receipt.py                                       # again: the new receipt links to the first
uv run provo verify receipts.jsonl --receipt-signer-key agent.pub    # check both, with only the public key
```

The first run installs what the folder's `uv.lock` names (a few seconds). Change a receipt in `receipts.jsonl` and
`provo verify` reports `BROKEN` at it. The [Getting started](../../docs/getting-started.md#quickstart-in-5-minutes)
guide walks through the code and the output.

`agent.seed` is the receipt signing key: keep it secret. The files the runs make are git-ignored.
