"""The base class of errors that carry the payment they ended, as `e.payment`."""

from __future__ import annotations

from typing import TYPE_CHECKING

from linkhash.core.errors import LinkHashError

if TYPE_CHECKING:
    from .block._payment import Payment


class CarriesPayment(LinkHashError, RuntimeError):
    """An error that carries the payment it ended.

    `e.payment` is given when the error is made, or set by the `payment()` block the error leaves. It is None until a
    block has one.

    Args:
        *args: The error's message and arguments, as for any exception.
        payment: The payment, if known yet.
    """

    def __init__(self, *args: object, payment: Payment | None = None) -> None:
        super().__init__(*args)
        self.payment = payment
