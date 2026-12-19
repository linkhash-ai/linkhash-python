"""`UCPChecks`: UCP's own receipt checks for `provo.verify()`."""

from __future__ import annotations

from ..._adapters.block._checks import RailChecks
from ._common import CHECKOUT_BINDING, RAIL


class UCPChecks(RailChecks):
    """UCP's own receipt checks, for `provo.verify(..., checks=[UCPChecks()])`.

    For each receipt: the resolution rule holds, `railDetail` names the same checkout as the offer, and the payment
    token was bound to this checkout when both are recorded.
    """

    rail = RAIL

    def check_receipt(self, r: dict, detail: dict) -> str | None:
        """Check one UCP receipt's own fields.

        Args:
            r: The receipt, as a dict.
            detail: Its `railDetail`.

        Returns:
            What is wrong, or None when the receipt passes.
        """
        problem = self.same(r, detail, [("sessionId", "offerRef")])
        if problem:
            return problem
        sid, bound = detail.get("sessionId"), detail.get("tokenBindingId")
        if sid and bound and detail.get("tokenBindingType") in (None, CHECKOUT_BINDING) and sid != bound:
            return "the payment token was bound to another checkout"
        return None
