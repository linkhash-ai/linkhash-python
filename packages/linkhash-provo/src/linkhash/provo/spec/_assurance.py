"""A receipt's declared assurance tiers, in its optional `assurance` field.

A receipt that declares none is "signed" alone. A chain's tier may only go up: a later receipt that declares less
than an earlier one is not allowed. See section 8.6 of the receipt spec (specs/provo-receipt-format.md).
"""

from __future__ import annotations

from collections.abc import Sequence

SIGNED, ANCHORED, LINKED, WITNESSED = "signed", "anchored", "linked", "witnessed"
TIERS = (SIGNED, ANCHORED, LINKED, WITNESSED)
DEFAULT = (SIGNED,)
_RANK = {SIGNED: 1, ANCHORED: 2, LINKED: 3}  # witnessed is beside these, not above them


def declared(receipt: dict) -> tuple[str, ...]:
    """The tiers a receipt declares; ("signed",) when it declares none. Only for a receipt problem() passed."""
    found = receipt.get("assurance")
    return tuple(found) if found else DEFAULT


def problem(receipt: dict) -> str | None:
    """What is wrong with a receipt's assurance field, or None: absent, or a list of distinct tier names."""
    if "assurance" not in receipt:
        return None
    found = receipt["assurance"]
    names = ", ".join(TIERS)
    if not isinstance(found, list) or not found or not all(isinstance(t, str) and t in TIERS for t in found):
        return f"malformed receipt: assurance is a non-empty list of tiers ({names}) (PRF §8.6)"
    if len(set(found)) != len(found):
        return "malformed receipt: assurance names each tier once (PRF §8.6)"
    return None


def _rank(receipt: dict) -> int:
    return max((_RANK.get(t, 0) for t in declared(receipt)), default=0)


def lowered(chain: Sequence[dict]) -> tuple[str, str | None] | None:
    """(error, receiptId) for the first receipt of a chain that declares a lower tier than one before it, else None."""
    highest = 0
    for receipt in chain:
        rank = _rank(receipt)
        if rank < highest:
            said = ", ".join(declared(receipt))
            return (
                f"its assurance ({said}) is lower than an earlier receipt's: a chain's tier may only go up",
                receipt.get("receiptId"),
            )
        highest = max(highest, rank)
    return None
