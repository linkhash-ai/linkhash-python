"""Whether a failed payment's held amount is kept as spent, because its money moved anyway.

A policy holds a payment's amount from its decision until the payment's block ends; then the receipt's status
decides (see `policy.counted`). One failed payment still moved money: MPP in Tempo's push mode, refused by the
seller after the transfer (`failed` with `credential_invalid`, `railDetail.mode` "push", and the transfer in
`railDetail.txHash`). The seller has the money, so the hold is kept at the offer's amount. Read from the receipt
alone, so a policy rebuilt from receipts counts it the same way.
"""

from __future__ import annotations

from linkhash.core.parse import dict_at

MOVED_THOUGH_FAILED = "credential_invalid"  # the code a refused push is failed with


def moved_though_failed(receipt: dict) -> bool:
    """Return whether a failed receipt's money moved anyway, so its hold is kept at the offer's amount."""
    outcome = dict_at(receipt, "outcome")
    if outcome.get("status") != "failed" or dict_at(outcome, "error").get("code") != MOVED_THOUGH_FAILED:
        return False
    detail = dict_at(receipt, "railDetail")
    return detail.get("rail") == "mpp" and detail.get("mode") == "push" and bool(detail.get("txHash"))
