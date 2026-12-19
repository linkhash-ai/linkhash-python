"""Vault countersignatures on anchors (section 4.4 of specs/linkhash-linked-records.md).

A vault countersigns an anchor to say it saw that anchor of a chain, right after the one it saw before: a signature
the chain key's holder can't make. Countersignatures are kept outside the anchor's hash, so anyone can remove one but
no one can forge one. A checker counts what is witnessed and compares that with what it expects.

Nothing in an anchor is dated by anyone but the chain key's holder. So a countersignature by a retired or leaked
vault key has nothing to date it before the retirement: it isn't counted, and the anchor still holds.
"""

from __future__ import annotations

from collections.abc import Sequence

from .vault import VaultKey, by_one_of, undated

__all__ = [
    "ANCHORED",
    "problem",
    "uncounted",
    "witnessed",
]

ANCHORED = "vault.anchored"


def _signed(found: object) -> bool:
    return isinstance(found, dict) and isinstance(found.get("statement"), dict)


def problem(anchor: dict, vaults: Sequence[str | VaultKey]) -> str | None:
    """Return what is wrong with an anchor's vault countersignatures, or None.

    Each must be by one of `vaults`, over this anchor, and agree with what the anchor says. One by a retired or
    leaked vault key is left uncounted rather than refused. One by a revoked key, by a key not given, or that doesn't
    verify, is refused.

    Args:
        anchor: The anchor, as a dict.
        vaults: The identity keys, or key histories, of the vaults whose countersignatures are trusted.
    """
    beside = anchor.get("countersignatures")
    if beside is None:
        return None
    if not isinstance(beside, list):
        return "malformed anchor: countersignatures is a list"
    for found in beside:
        if not _signed(found):
            continue
        said = found["statement"]
        if said.get("type") != ANCHORED:
            return "a countersignature beside the anchor isn't of an anchor (vault.anchored)"
        wrong = by_one_of(found, tuple(vaults), kind=ANCHORED, anchor_hash=anchor.get("anchorHash"))
        if wrong and not undated(found, tuple(vaults), kind=ANCHORED, anchor_hash=anchor.get("anchorHash")):
            return f"a countersignature beside the anchor: {wrong}"
        # An uncounted countersignature is no fault of the anchor's, since it could be removed anyway. But it still
        # says what the vault signed, so it must agree with the anchor.
        for name in ("anchorId", "root", "prevAnchorRoot"):
            if name in said and said[name] != anchor.get(name):
                return f"a countersignature beside the anchor names another {name}"
    return None


def _undated(anchor: dict, found: dict, vaults: Sequence[str | VaultKey]) -> str | None:
    """Return why a countersignature is left uncounted, or None if it counts or `problem()` refuses it."""
    if not vaults or by_one_of(found, tuple(vaults), kind=ANCHORED, anchor_hash=anchor.get("anchorHash")) is None:
        return None
    return undated(found, tuple(vaults), kind=ANCHORED, anchor_hash=anchor.get("anchorHash"))


def uncounted(anchor: dict, vaults: Sequence[str | VaultKey]) -> list[str]:
    """Return why each uncounted vault countersignature on the anchor is left out.

    One is left out when its vault key was retired or leaked and nothing but the agent dates it before then. Call it
    after `problem()` has passed.

    Args:
        anchor: The anchor, as a dict.
        vaults: The vaults' keys, as `problem()` takes them.
    """
    found = [c for c in anchor.get("countersignatures") or () if _signed(c) and c["statement"].get("type") == ANCHORED]
    return [why for c in found if (why := _undated(anchor, c, vaults))]


def witnessed(anchor: dict, vaults: Sequence[str | VaultKey] = ()) -> bool:
    """Return whether the anchor carries a vault countersignature that counts. Call it after `problem()` has passed.

    Args:
        anchor: The anchor, as a dict.
        vaults: The vaults' keys, as `problem()` takes them.
    """
    return any(
        _signed(c) and c["statement"].get("type") == ANCHORED and _undated(anchor, c, vaults) is None
        for c in anchor.get("countersignatures") or ()
    )
