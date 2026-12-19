"""`pov_outcome()`: UCP's events mapped to outcomes, for the outcome vocabulary's conformance vectors.

Each event is the checkout `complete` returned, mapped by `checkout_outcome()`, the function the receipts use. It
reads the checkout through UCP's SDK, as the receipts do, so it needs ucp-sdk installed. `provo pov-conformance` runs
it against specs/pov-vectors/ucp.json."""

from __future__ import annotations

from ..._adapters._conformance import as_carried
from ...spec.outcome import Outcome
from ._models import require
from ._outcome import checkout_outcome


def pov_outcome(event: dict) -> Outcome:
    """Map one UCP event to the outcome its receipt would carry.

    Args:
        event: The event: `event["checkout"]` is the checkout as the business returned it, and `event["offer"]`
            the offer, if any.

    Returns:
        The outcome, as a receipt carries it.

    Raises:
        ImportError: UCP's SDK isn't installed; the error says what to install.
    """
    require("UCP's conformance mapping")
    return as_carried(checkout_outcome(event["checkout"], event.get("offer"), {}))
