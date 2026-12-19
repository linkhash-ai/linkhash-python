"""Verdicts: every decision made about one payment, and the one answer they combine to.

A decision is one policy's answer: a rail's own controls, the user's mandate, or a `policy()`. A verdict keeps them
all in the order made, innermost first, and gives the answer once: deny if an enforced decision denied, else ask if
one asked, else allow. A shadow decision is kept but never counts.
"""

from __future__ import annotations

from collections.abc import Iterable

from ._ids import new_decision_id
from .names import PolicyMode, VerdictKind

__all__ = [
    "KINDS",
    "MODES",
    "deciding",
    "decision",
    "policy_ids",
]

KINDS = tuple(VerdictKind)
MODES = tuple(PolicyMode)
_KEYS = ("kind", "decisionId", "policyId", "policyMode", "policyVersion", "reasons", "decisionToken")
# What a decision may also carry: the vault's approval countersignature, or why it is missing.
_OPTIONAL = ("vaultCountersignature",)


def decision(
    kind: VerdictKind | str,
    reasons: Iterable[object] = (),
    *,
    decision_id: str | None = None,
    policy_id: str | None = None,
    policy_mode: PolicyMode | str = PolicyMode.LOCAL,
    policy_version: int | str | None = None,
    token: str | None = None,
) -> dict:
    """Return one decision, as a receipt's verdict holds it.

    Args:
        kind: allow, deny or ask.
        reasons: Why, as short codes.
        decision_id: The decision's id. A new one unless given.
        policy_id: Which policy decided. None for a rail's own controls and a user's mandate.
        policy_mode: local, enforce or shadow.
        policy_version: The policy's version.
        token: The decision token, when whoever decided signed one. A policy service signs every verdict, and the
            library signs a local allow.

    Raises:
        ValueError: `kind` or `policy_mode` isn't one of the known values.
    """
    if kind not in KINDS:
        raise ValueError(f"a decision is one of {', '.join(KINDS)}, not {kind!r}")
    if policy_mode not in MODES:
        raise ValueError(f"a decision's mode is one of {', '.join(MODES)}, not {policy_mode!r}")
    return {
        "kind": str(kind),  # a receipt holds plain strings
        "decisionId": decision_id or new_decision_id(),
        "policyId": policy_id,
        "policyMode": str(policy_mode),
        "policyVersion": policy_version,
        "reasons": [str(r) for r in reasons],
        "decisionToken": token,
    }


def combined_kind(decisions: Iterable[dict]) -> str:
    """Return deny if an enforced decision denied, else ask if one asked, else allow. Shadow decisions don't count."""
    kinds = {d.get("kind") for d in decisions if d.get("policyMode") != "shadow"}
    return "deny" if "deny" in kinds else "ask" if "ask" in kinds else "allow"


def combine(decisions: Iterable[dict] | None) -> dict | None:
    """Return the verdict for decisions in the order made, or None when nothing decided."""
    decisions = [dict(d) for d in decisions or ()]
    if not decisions:
        return None
    return {"kind": combined_kind(decisions), "decisions": decisions}


def deciding(verdict: dict | None) -> dict | None:
    """Return the decision that gave a deny or ask its answer: the first enforced deny, else the first enforced ask.

    Args:
        verdict: A receipt's verdict, or None.

    Returns:
        The decision, or None for allow, or no verdict.
    """
    decisions = [d for d in (verdict or {}).get("decisions") or () if d.get("policyMode") != "shadow"]
    for kind in ("deny", "ask"):
        for d in decisions:
            if d.get("kind") == kind:
                return d
    return None


def policy_ids(receipt: dict) -> set:
    """Return the ids of the policies that decided this receipt's payment, whatever they answered.

    Args:
        receipt: The receipt, as a dict.
    """
    verdict = receipt.get("verdict") if isinstance(receipt, dict) else None
    decisions = verdict.get("decisions") if isinstance(verdict, dict) else None
    if not isinstance(decisions, list):
        return set()
    return {d["policyId"] for d in decisions if isinstance(d, dict) and isinstance(d.get("policyId"), str)}


def problem(verdict: object) -> str | None:
    """Return what is wrong with a receipt's verdict, or None: its shape, and its kind as its decisions combine.

    Never raises on hostile input."""
    if verdict is None:
        return None
    if not isinstance(verdict, dict) or set(verdict) != {"kind", "decisions"}:
        return "malformed verdict: it has kind and decisions, and nothing else (PRF §3)"
    decisions = verdict["decisions"]
    if not isinstance(decisions, list) or not decisions:
        return "malformed verdict: decisions is a non-empty list (a verdict with nothing decided is null)"
    for d in decisions:
        if not isinstance(d, dict) or not set(_KEYS) <= set(d) <= {*_KEYS, *_OPTIONAL}:
            return f"malformed decision: it has exactly {', '.join(_KEYS)} (and may have {', '.join(_OPTIONAL)})"
        if "vaultCountersignature" in d and not isinstance(d["vaultCountersignature"], dict):
            return "malformed decision: vaultCountersignature is the vault's countersignature, or why it is missing"
        if d["kind"] not in KINDS or d["policyMode"] not in MODES:
            return "malformed decision: kind or policyMode isn't one PRF §3.8 names"
        if not isinstance(d["decisionId"], str) or not d["decisionId"]:
            return "malformed decision: every decision has a decisionId"
        if d["policyId"] is not None and (not isinstance(d["policyId"], str) or not d["policyId"]):
            return "malformed decision: policyId is a non-empty string, or null"
        if not isinstance(d["reasons"], list) or not all(isinstance(r, str) for r in d["reasons"]):
            return "malformed decision: reasons is a list of strings"
        if d["decisionToken"] is not None and not isinstance(d["decisionToken"], str):
            return "malformed decision: a decision token is a string"
    if verdict["kind"] != combined_kind(decisions):
        return f"the verdict says {verdict['kind']!r}, but its decisions combine to {combined_kind(decisions)!r}"
    return None
