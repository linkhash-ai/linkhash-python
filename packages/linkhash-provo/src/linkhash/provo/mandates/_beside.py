"""Match the AP2 presentations kept beside receipts to those receipts, for `check_chain()`.

An implementation such as `SaltedPersonal` keeps `intent.mandate` null and gives the presentation as
`receipt.beside["mandate"]`. A receipt that carries its own presentation is checked with it. One that doesn't is
checked with the one given for it, or else with one given for a receipt of the same `mandateRef`, since a
resolution keeps the `mandateRef` of the receipt it resolves.
"""

from __future__ import annotations

from collections.abc import Mapping

PREFIX = "ap2"


def _ref(r: dict) -> str:
    return str((r.get("intent") or {}).get("mandateRef") or "")


def checked(mandates: Mapping[str, str] | None, receipts: list[dict]) -> dict[str, str]:
    """Return `mandates` as `{receiptId: presentation}`, each for a receipt made under an AP2 mandate; {} for None.

    Raises:
        TypeError: `mandates` isn't a mapping of strings to strings.
        ValueError: It names a receipt that isn't given, or one made under no AP2 mandate.
    """
    if mandates is None:
        return {}
    if not isinstance(mandates, Mapping):
        raise TypeError("mandates: {receiptId: the AP2 presentation kept beside that receipt}")
    by_id = {r.get("receiptId"): r for r in receipts}
    for rid, presentation in mandates.items():
        if not isinstance(rid, str) or not isinstance(presentation, str) or not presentation:
            raise TypeError("mandates: {receiptId: the AP2 presentation kept beside that receipt}, both strings")
        if rid not in by_id:
            raise ValueError(f"mandates: no receipt {rid} among the receipts given")
        if not _ref(by_id[rid]).startswith(f"{PREFIX}:"):
            raise ValueError(f"mandates: receipt {rid} wasn't made under an AP2 mandate (its intent.mandateRef)")
    return dict(mandates)


def by_ref(given: dict[str, str], receipts: list[dict]) -> dict[str, str]:
    """Return `{mandateRef: a presentation given for a receipt of it}`, for receipts given none of their own."""
    refs = {r.get("receiptId"): _ref(r) for r in receipts}
    return {refs[rid]: presentation for rid, presentation in given.items() if rid in refs}


def presented(r: dict, given: dict[str, str], refs: dict[str, str]) -> str | None:
    """Return the presentation a receipt is checked with: its own, the one beside it, or one for its mandateRef."""
    return (r.get("intent") or {}).get("mandate") or given.get(r.get("receiptId") or "") or refs.get(_ref(r))


def conflicting(r: dict, given: dict[str, str]) -> bool:
    """Return whether the presentation given beside a receipt differs from the one it carries."""
    inside, beside = (r.get("intent") or {}).get("mandate"), given.get(r.get("receiptId") or "")
    return bool(inside and beside and inside != beside)
