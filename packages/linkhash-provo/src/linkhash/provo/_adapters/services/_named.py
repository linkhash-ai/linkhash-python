"""What became of an ask, for payments: the payment, its verdict or the ApprovalRequired that carries it resolved to
the id the engine is asked by.

    try:
        p = pay(url, rails=rails, idempotency_key="k1", prev_hash=last)  # rails = setup(config, policy=limits)
    except ApprovalRequired as asked:
        if limits.wait_for_answer(asked, timeout=600) == "approved":
            ...                                 # pay again: the engine decides it as approved
"""

from __future__ import annotations

from ...spec.verdicts import deciding


def named(about: object) -> str:
    """The id to ask the engine by: an ask's, or that of the decision that asked. about: either id; the engine's
    verdict; the payment block that was asked about; or the ApprovalRequired that carries it. Raises ValueError
    when it names no ask, before the engine is asked anything."""
    if not isinstance(about, str):
        about = getattr(about, "payment", None) or about
        receipt = getattr(about, "receipt", None)
        verdict = (receipt.to_dict() if receipt is not None else {}).get("verdict") or {}
        asking = deciding(verdict) or {}
        about = getattr(about, "decision_id", None) or asking.get("decisionId")
    if not isinstance(about, str) or not about:
        raise ValueError(
            "this names no ask: give the ApprovalRequired, its payment, the verdict, or the decision's or the ask's id"
        )
    return about
