"""A payment's own price ceiling, the most this one payment may cost.

`pay(quote)` sets the quoted price as the ceiling. A higher price fails as `price_exceeded` before any policy is
asked, so the receipt's verdict holds no policy decision. A price within the ceiling that a policy refuses is still
`policy_blocked`.
"""

from __future__ import annotations

import contextvars
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING

from ..spec.outcome import ErrorCode, Outcome, Stage
from ..spec.policy import plain
from .block._errors import PolicyBlocked

if TYPE_CHECKING:
    from .block._block_state import BlockState

BY = "ceiling"  # the block state's denied_by when the ceiling stopped the payment

_open: contextvars.ContextVar[dict | None] = contextvars.ContextVar("provo_ceiling", default=None)


class PriceExceeded(PolicyBlocked):
    """Raised when the merchant asks more than the payment's ceiling, the quoted price for `pay(quote)`.

    Nothing was signed. The receipt (`failed`, `price_exceeded`) is on `e.payment.receipt`. A subclass of
    `PolicyBlocked`, so code that handles a refusal handles this too.
    """


@dataclass(frozen=True)
class Ceiling:
    """The most one payment may cost, as a Money dict. Checked before the call's policies."""

    money: dict


@contextmanager
def opened_beside(ceiling: Ceiling) -> Iterator[Ceiling]:
    """Apply the ceiling to the `payment()` blocks opened inside."""
    from .block._state import close_block, open_block

    open_block(_open, ceiling.money)
    try:
        yield ceiling
    finally:
        close_block()


def current() -> dict | None:
    """Return the ceiling open in this context, as a Money dict, or None."""
    return _open.get()


def over(ceiling: dict | None, amount: dict | None) -> str | None:
    """Return why `amount` (the most the rail will charge) is above the ceiling, or None.

    None also when either is unknown, since there is nothing to compare. A different currency counts as above.
    """
    if ceiling is None or amount is None:
        return None
    try:
        asked, most = Decimal(str(amount["amount"])), Decimal(str(ceiling["amount"]))
    except (KeyError, TypeError, InvalidOperation):
        return None
    currency, allowed = amount.get("currency"), ceiling.get("currency")
    if currency != allowed:
        return f"the price is in {currency}, and this payment's ceiling in {allowed}: Provo converts nothing"
    if asked > most:
        return f"the price, {plain(asked)} {currency}, is above this payment's ceiling, {plain(most)} {currency}"
    return None


def stop_if_over(state: BlockState, amount: dict | None) -> str | None:
    """Stop the block's payment before signing if `amount` is above its ceiling; return the reason, or None."""
    reason = over(state.ceiling, amount)
    if reason is not None:
        state.denied, state.denied_id, state.denied_by = reason, None, BY
    return reason


def stopped(state: BlockState) -> bool:
    """Whether the block's payment was stopped by its ceiling."""
    return state.denied_by == BY


def outcome(state: BlockState) -> Outcome:
    """Return the outcome `failed` / `price_exceeded` at the authorize stage (outcome vocabulary, section 7.1)."""
    return Outcome.failed(ErrorCode.PRICE_EXCEEDED, Stage.AUTHORIZE, message=state.denied)
