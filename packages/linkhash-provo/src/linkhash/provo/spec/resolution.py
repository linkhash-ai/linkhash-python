"""The resolution rule, checked in chain order.

A receipt that resolves an earlier one points to an earlier, still unresolved receipt for the same payment, at most
once, and is itself final. Where the pointer lives is the rail's business (x402 keeps it in
`railDetail.resolvesReceiptId`), so a rail's checks pass it in. See section 3.3 of the receipt spec.
"""

from linkhash.core.parse import dict_at

__all__ = [
    "ResolutionCheck",
]

_UNRESOLVED = ("settlement_unknown", "pending")
_FINAL = ("settled", "failed", "policy_blocked", "cancelled", "escrowed", "released")


class ResolutionCheck:
    """Checks the resolution rule over one chain, receipt by receipt.

    Args:
        windowed: Whether the chain is a window, so the receipt resolved may come before it.
    """

    def __init__(self, windowed: bool = False) -> None:
        self.seen: dict = {}  # receiptId -> (idempotencyKey, status)
        self.resolved: set = set()
        self.windowed = windowed  # a window of a chain: what it resolves may be before the window

    def check(self, r: dict, target_id: object) -> str | None:
        """Return what is wrong with the receipt as a resolution, or None, and remember it.

        Args:
            r: The next receipt in the chain.
            target_id: The receiptId it resolves, or None.
        """
        outcome = dict_at(r, "outcome")
        if target_id is not None:
            if not isinstance(target_id, str):
                return "the resolved receipt id is malformed"
            target = self.seen.get(target_id)
            if target is None and not self.windowed:
                return "it resolves no earlier receipt in this chain"
            if target is not None:  # before a window's start, the receipt it resolves can't be read; the rest holds
                if target[0] != r.get("idempotencyKey"):
                    return "it resolves a receipt for another payment"
                if target[1] not in _UNRESOLVED:
                    return f"it resolves a receipt that was already final ({target[1]})"
            if target_id in self.resolved:
                return "it resolves a receipt that was already resolved"
            if outcome.get("status") not in _FINAL:
                return "it resolves a receipt, but isn't final itself"
            self.resolved.add(target_id)
        self.seen[r.get("receiptId")] = (r.get("idempotencyKey"), outcome.get("status"))
        return None
