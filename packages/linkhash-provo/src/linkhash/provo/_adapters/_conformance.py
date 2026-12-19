"""Shared by each rail's conformance mapping (`pov_outcome`): an outcome completed as its receipt would carry it."""

from __future__ import annotations

from datetime import UTC, datetime

from ..spec.outcome import RECONCILE_WINDOW, Outcome, Status


def as_carried(o: Outcome) -> Outcome:
    """Return the outcome with the `reconcileBy` a `settlement_unknown` receipt carries, counted from now.

    A receipt sets it from its `finalAt`; filling it in makes the whole outcome a conformance vector checks.
    """
    if o.status is Status.SETTLEMENT_UNKNOWN and o.reconcile_by is None:
        o.reconcile_by = datetime.now(UTC) + RECONCILE_WINDOW
    return o
