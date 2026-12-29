"""Every rail's own receipt checks, which `verify()` runs unless it is given others."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from linkhash.core.verify import ChainChecks


def every_rail_checks() -> list[ChainChecks]:
    """Each rail's checks: x402's, MPP's, ACP's, UCP's and the card rail's.

    Each skips the other rails' receipts, and none needs its rail's SDK, except to check a payment channel's
    vouchers. They are imported here, when first asked
    for, since the rails are built on the spec and not the other way round.
    """
    from ..rails.acp import ACPChecks
    from ..rails.card import CardChecks
    from ..rails.mpp import MPPChecks
    from ..rails.ucp import UCPChecks
    from ..rails.x402 import X402Checks

    return [X402Checks(), MPPChecks(), ACPChecks(), UCPChecks(), CardChecks()]
