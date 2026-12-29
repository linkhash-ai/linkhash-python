"""The errors a payment block raises: no block open, a second payment in one, a refusal, an engine that couldn't
answer, an approval asked for, and a payment that didn't settle."""

from __future__ import annotations

from datetime import timedelta

from linkhash.core.errors import LinkHashError

from .._carries_payment import CarriesPayment


class OnePaymentPerBlock(LinkHashError, RuntimeError):
    """Raised for a second payment inside one payment block. The second payment isn't made.

    On x402, its SDK raises its own `PaymentError` instead."""


class NoPaymentBlock(LinkHashError, RuntimeError):
    """Raised when an attached client pays where no payment block is open. The payment isn't made.

    On x402, its SDK raises its own `PaymentError` instead, and a card a `RuntimeError`.

    A worker thread doesn't inherit the block: run its work in `contextvars.copy_context()`.
    """


# Why an attached client won't pay outside a block, and why a block pays once.
NO_BLOCK = (
    "no payment() block is open here, so nothing is paid "
    "(paying from a thread? run its work in contextvars.copy_context())"
)


ONE_ATTEMPT = "this payment() block's payment was refused or has ended: open a new block to try again"


APPROVAL_WINDOW = timedelta(days=1)  # how long an asked payment waits for a person, when its offer doesn't say


class PolicyBlocked(CarriesPayment):
    """Raised when a policy refused the payment, or the payment couldn't be decided. Nothing was signed.

    The receipt says `policy_blocked` and names the decision. It is on the payment block, which the error carries
    as `e.payment` once it leaves the block.
    """


class PolicyUnavailable(PolicyBlocked):
    """Raised when a policy couldn't decide the payment because its engine couldn't be reached or answer.

    Nothing was signed or decided. The receipt says `failed` with `policy_unavailable` and `retry_later`; the error
    carries the block as `e.payment`. Pay again with the same idempotency key once the engine answers.
    """


class MandateViolation(PolicyBlocked):
    """Raised when the payment would break the user's AP2 mandate. The payment isn't made.

    The receipt says `policy_blocked`, with the reason. The error carries the block as `e.payment`.
    """


class ApprovalRequired(CarriesPayment):
    """Raised when a policy asks for a person's approval first. Nothing was signed.

    The receipt says `pending` with `human_approval`, and names the decision that asked. The error carries the
    block as `e.payment`.
    """


class PaymentNotSettled(CarriesPayment):
    """Raised by `raise_for_status()` when the payment didn't settle, or may have but can't tell yet.

    A receipt that says `failed`, `policy_blocked` or `cancelled` didn't settle. One that says `settlement_unknown`
    may have: resolve it, and never pay again. The error carries the block as `e.payment`, and its cause is the
    error that ended the request, if any.
    """


# A receipt in one of these ended without paying, or can't tell yet: raise_for_status() raises.
NOT_PAID = ("failed", "policy_blocked", "cancelled", "settlement_unknown")
