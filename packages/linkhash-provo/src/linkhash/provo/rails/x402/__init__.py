"""The x402 rail: signed receipts for the payments your x402 client makes.

`attach()` hooks into your x402 client and returns the HTTP client to pay through. Each paid request inside a
`payment()` block gets one receipt, linked to your previous one. `quote()` asks the price without paying.
`resolve()` reads the chain to settle a payment whose reply was lost, and `resolve_channel()` records what a
batch-settlement channel did on chain. `X402Checks` checks x402 receipts in `provo.verify()`. The x402 SDK is
imported only when `attach()` runs.

    session = attach(LocalSigner(agent_seed), client, policy=limits)  # an x402ClientSync gives a requests.Session
    with payment(agent_name="briefing-agent", idempotency_key="brief-2026-11-02", prev_hash=last_hash) as p:
        session.get(url)
    last_hash = p.receipt.receipt_hash
"""

from ..._adapters.block._payment import Payment, payment
from ._attach import attach
from ._channel import resolve_channel
from ._checks import X402Checks
from ._common import caip2
from ._conformance import pov_outcome  # for the outcome vocabulary's conformance vectors
from ._lookups import LookupUnavailable, X402Config, X402Lookups, lookup_data
from ._quote import aquote, quote
from ._resolve import resolve

__all__ = [
    "LookupUnavailable",
    "Payment",
    "X402Checks",
    "X402Config",
    "X402Lookups",
    "aquote",
    "attach",
    "caip2",
    "lookup_data",
    "payment",
    "pov_outcome",
    "quote",
    "resolve",
    "resolve_channel",
]
