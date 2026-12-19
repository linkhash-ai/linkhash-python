"""Map a card's Stripe Issuing events to an outcome, for the outcome vocabulary's conformance vectors
(specs/pov-vectors/cards.json), with the same functions the card rail's receipts use.
"""

from __future__ import annotations

from ...._adapters._conformance import as_carried
from ....spec.outcome import Outcome
from .._outcome import charges_outcome
from ._issuer import charge_of


def pov_outcome(event: dict) -> Outcome:
    """Return the outcome a card payment's Stripe Issuing authorizations imply.

    Args:
        event: A conformance vector's event: `authorizations`, the Stripe Issuing authorization objects the merchant
            made during the payment, as its API returns them; `currency`; and `keepOpen`, whether the card stays open
            for a later charge.

    Returns:
        The outcome, as a receipt would carry it.
    """
    charges = [charge_of(a) for a in event.get("authorizations") or ()]
    return as_carried(charges_outcome(charges, event.get("currency"), {}, keep_open=bool(event.get("keepOpen"))))
