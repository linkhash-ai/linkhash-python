"""Resolve an x402 payment whose outcome is open (`settlement_unknown`, or pending on the network) by asking the
chain.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from ..._internal.block._receipts import check_own_receipt as _check_own_receipt
from ..._internal.block._receipts import resolving_receipt
from ...spec.receipt import Receipt, as_dict
from ._common import log
from ._lookups import X402Config, X402Lookups

if TYPE_CHECKING:
    from linkhash.core.signing import RecordSigner


def resolve(
    receipt: Receipt | dict, *, prev_hash: str | None, signer: RecordSigner, config: X402Config | None = None
) -> Receipt | None:
    """Ask the chain what happened to a payment whose reply was lost, or that is still pending on the network.

    The receipt's `railDetail` records what finds the payment on its chain. Never pays again.

    Args:
        receipt: The open receipt. It must verify under `signer`'s key, since its details are read and what is found
            is signed.
        prev_hash: The hash of your newest receipt; the new receipt is linked after it.
        signer: The key that signed the open receipt; it signs the new one.
        config: The RPC URL per network, and other lookup settings.

    Returns:
        A new receipt that resolves the open one (section 3.3 of the receipt spec, specs/provo-receipt-format.md) if the
        chain can tell, else None. A network error reaching the chain also gives None.

    Raises:
        ValueError: The receipt was edited or wasn't signed by `signer`, it records no amount and the chain shows
            the payment went through, or `config` has no RPC for its network.
    """
    d = as_dict(receipt)
    _check_own_receipt(d, signer)
    outcome = d["outcome"]
    if outcome["status"] != "settlement_unknown" and outcome.get("pendingReason") != "network":
        return None  # only what may have moved and isn't final: unknown, or sent and not yet confirmed
    try:
        outcome = X402Lookups(config).get_outcome(d)
    except (OSError, json.JSONDecodeError) as e:  # unreachable, timed out, or not JSON: ask again later
        log.warning("x402: couldn't reach the rail to resolve %s: %s", d.get("receiptId"), e)
        return None
    if outcome is None or not outcome.is_terminal:
        return None
    return resolving_receipt(d, outcome, rail="x402", via="chain_query", prev_hash=prev_hash, signer=signer)
