"""Map ACP checkout sessions to outcomes for the outcome vocabulary's conformance vectors
(specs/pov-vectors/acp.json), with the same function ACP's receipts use.
"""

from __future__ import annotations

from ..._adapters._conformance import as_carried
from ...spec.outcome import Outcome
from ._outcome import session_outcome


def pov_outcome(event: dict) -> Outcome:
    """Return the outcome a checkout session implies.

    Args:
        event: A conformance vector's event: `session`, the checkout session as the merchant returned it, and
            optionally `offer`.

    Returns:
        The outcome, as a receipt would carry it.
    """
    return as_carried(session_outcome(event["session"], event.get("offer"), {}))
