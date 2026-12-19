"""The user's AP2 mandates open around a payment, and what each covers. A mandate decides only where the rail
carries it, and only after the policies allowed the payment."""

from __future__ import annotations

import contextvars
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ...mandates.ap2 import Mandate


MAX_MANDATE_REF = 256


# The user's AP2 mandates open around the payment, from mandate() blocks or pay(mandates=), at most one per currency.
# A mandate decides only where the rail carries it (a UCP checkout under UCP's AP2 extension), and only after the
# policies allowed the payment: it never decides alone.
_mandates: contextvars.ContextVar[tuple] = contextvars.ContextVar("provo_mandates", default=())


def with_mandate(held: tuple, m: Mandate) -> tuple:
    """held, and m, open together: at most one mandate per currency. Raises ValueError for two that count the same,
    before anything is sent: which would decide its payments?"""
    from ...mandates.ap2._mandate import overlapping

    if m in held:
        return held
    for other in held:
        clash = overlapping(m, other)
        if clash:
            raise ValueError(f"two mandates count {clash}: give one mandate per currency")
    return (*held, m)


def covering(mandates: Sequence[Mandate] | None, currency: str | None) -> Any:
    """The one mandate that counts this currency; None when none does."""
    return next((m for m in mandates or () if m.covers(currency)), None)


def uncovered(mandates: Sequence[Mandate], currency: str | None) -> str:
    """Why no mandate decides a checkout in this currency: what each mandate counts."""
    from ...mandates.ap2._mandate import mandate_counts

    counts = "; ".join(mandate_counts(m) for m in mandates)
    return f"ap2: no mandate counts {currency} ({counts}): a mandate counts its own currency only: nothing is converted"
