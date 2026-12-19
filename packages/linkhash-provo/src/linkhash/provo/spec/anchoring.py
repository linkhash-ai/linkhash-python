"""Anchors over a chain of payment receipts: `linkhash.core`'s anchors, checked against the receipt key.

An anchor closes a window of an agent's receipts under a Merkle root, signed with the receipt key and linked to the
anchor before it. Keep anchors beside the receipts. See section 8.3 of the receipt spec
(specs/provo-receipt-format.md).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

from linkhash.core.anchors import AnchorReport, check_anchors
from linkhash.core.anchors import anchor as _anchor
from linkhash.core.parse import dict_at

from .receipt import as_dict

if TYPE_CHECKING:
    from linkhash.core.key_lists import PublicKeys
    from linkhash.core.signing import RecordSigner

    from .receipt import Receipt

__all__ = [
    "anchor",
]


def _dicts(receipts: Iterable[Receipt | dict]) -> list[dict]:
    return [as_dict(r) for r in receipts]


def anchor(receipts: Sequence[Receipt | dict], signer: RecordSigner, *, prev: dict | None = None) -> dict:
    """Close a window of a chain of receipts under a signed anchor.

    Keep what it returns beside the receipts, and pass it as `prev` to the next call.

    Args:
        receipts: The chain's receipts after the last anchor's window, in chain order, as dicts or `Receipt`s.
        signer: The receipt key that signed the window's last receipt. That is the chain's key now, so a window may
            span a key change.
        prev: The anchor before this one, or None for the chain's first anchor.

    Returns:
        The anchor, as a dict.

    Raises:
        ValueError: The window is empty, its receipts aren't consecutive, or another key signed its last receipt.
    """
    window = _dicts(receipts)
    if window and dict_at(window[-1], "agent").get("keyFingerprint") != signer.fingerprint:
        last = window[-1].get("receiptId")
        raise ValueError(
            f"receipt {last}, the window's last, wasn't signed with this key: an anchor is signed with its chain's key"
        )
    name = dict_at(window[0], "agent").get("name") if window else None
    return _anchor(window, signer, prev=prev, name=name if isinstance(name, str) else None)


def check(
    receipts: Sequence[dict], anchors: Sequence, public_keys: PublicKeys, continue_from: Iterable[object] = ()
) -> AnchorReport:
    """Check the anchors as `linkhash.core.check_anchors()` does, and their keys.

    Each anchor must be signed with the key that signed its window's last receipt. Another key, however valid,
    anchors nothing of this chain."""
    found = check_anchors(receipts, anchors, public_keys, continue_from=continue_from)
    if not found.ok:
        return found
    signed_by = {r.get("receiptId"): dict_at(r, "agent").get("keyFingerprint") for r in receipts}
    for a in anchors:
        if signed_by.get(a["window"]["toReceipt"]) != a["agent"]["keyFingerprint"]:
            return replace(
                found,
                ok=False,
                broken_at=a.get("anchorId"),
                error="it is signed with another key than its window's last receipt",
            )
    return found
