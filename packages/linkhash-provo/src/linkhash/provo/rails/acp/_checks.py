"""ACP's own receipt checks: `verify(..., checks=[ACPChecks()])`."""

from __future__ import annotations

from ..._adapters.block._checks import RailChecks
from ._common import RAIL


class ACPChecks(RailChecks):
    """ACP's own checks, for `verify(..., checks=[ACPChecks()])`.

    Beyond the resolution rule every rail checks, `railDetail` must agree with the offer (the same session), and the
    delegated allowance must be for this checkout session when both are recorded.
    """

    rail = RAIL

    def check_receipt(self, r: dict, detail: dict) -> str | None:
        """Check one ACP receipt's rail details against its offer.

        Args:
            r: The receipt.
            detail: Its `railDetail`.

        Returns:
            What's wrong, or None.
        """
        problem = self.same(r, detail, [("sessionId", "offerRef")])
        if problem:
            return problem
        sid, allowed = detail.get("sessionId"), detail.get("allowanceSessionId")
        if sid and allowed and sid != allowed:
            return "the delegated allowance was for another checkout session"
        return None
