"""A quote: what a counterparty would charge, and what policy says about it, before anything is paid.

A quote makes no receipt. Its status is always one of `QuoteStatus`, never a bare None.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from .outcome import _RETRYABLE_ACTIONS, DEFAULT_RETRY_ACTION, ErrorCode, OutcomeError

__all__ = [
    "Quote",
    "QuoteStatus",
]


class QuoteStatus(StrEnum):
    """What a quote found.

    `offered`: the counterparty named its terms. `free`: it answered without asking for payment. `unsupported`: this
    client can't pay through it (cards can't ask a price, for example). `unavailable`: there is no usable offer now
    (unreachable, timed out, refused, or a checkout that's closed or not ready).
    """

    OFFERED = "offered"
    FREE = "free"
    UNSUPPORTED = "unsupported"
    UNAVAILABLE = "unavailable"


def quote_error(code: ErrorCode, message: str | None = None) -> OutcomeError:
    """Return an outcome error for a quote, with the code's default retry action."""
    action = DEFAULT_RETRY_ACTION[code]
    return OutcomeError(code=code, retryable=action in _RETRYABLE_ACTIONS, retry_action=action, message=message)


@dataclass(frozen=True, kw_only=True)
class Quote:
    """What a counterparty would charge, and what policy says about it. `provo.quote()` returns one.

    Attributes:
        status: Which case this is (see `QuoteStatus`). `unsupported` and `unavailable` say why in `error`.
        rail: The rail quoted.
        offer: The offer object a receipt would carry, when offered.
        verdict: What policy said, or None when no policy ran.
        error: Why it can't be paid, for `unsupported` and `unavailable`.
        checkout: On ACP and UCP, the id of the checkout this quote opened or read, to pay or cancel.
        alternatives: Every other option's quote, each saying why it wasn't chosen.
        plan: What `pay()` pays; opaque.
    """

    status: QuoteStatus
    rail: str
    offer: dict | None = None
    verdict: dict | None = None
    error: OutcomeError | None = None
    checkout: str | None = None
    alternatives: tuple[Quote, ...] = ()
    plan: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.status is QuoteStatus.OFFERED and self.offer is None:
            raise ValueError("an offered quote carries its offer")
        if self.status in (QuoteStatus.UNSUPPORTED, QuoteStatus.UNAVAILABLE) and self.error is None:
            raise ValueError(f"an {self.status.value} quote says why, in error")
        if self.status in (QuoteStatus.OFFERED, QuoteStatus.FREE) and self.error is not None:
            raise ValueError(f"an {self.status.value} quote has no error")
        if (self.verdict or {}).get("kind") == "allow" and self.status is not QuoteStatus.OFFERED:
            raise ValueError("allow comes only with an offer")  # price rules need a price

    @classmethod
    def unsupported(cls, rail: str, code: ErrorCode, message: str, offer: dict | None = None) -> Quote:
        """Return a quote this client can't pay through.

        Args:
            rail: The rail quoted.
            code: Why, as an error code.
            message: Why, in words.
            offer: The counterparty's offer, if it made one.
        """
        return cls(status=QuoteStatus.UNSUPPORTED, rail=rail, offer=offer, error=quote_error(code, message))

    @classmethod
    def unavailable(cls, rail: str, code: ErrorCode, message: str) -> Quote:
        """Return a quote with no usable offer now.

        Args:
            rail: The rail quoted.
            code: Why, as an error code.
            message: Why, in words.
        """
        return cls(status=QuoteStatus.UNAVAILABLE, rail=rail, error=quote_error(code, message))

    @property
    def payable(self) -> bool:
        """Whether `pay(q)` can pay what `quote()` chose.

        True for an offer nothing refused, and for a card's quote, which can't ask a price (its limit is the
        ceiling)."""
        return bool(getattr(self.plan, "payable", False))

    @property
    def allowed(self) -> bool:
        """Whether it is offered and nothing refused it (policy allowed it, or no policy ran)."""
        return self.status is QuoteStatus.OFFERED and (self.verdict or {}).get("kind") != "deny"

    def to_dict(self) -> dict:
        """Return the quote as JSON-ready data, with its alternatives."""
        out = {
            "status": self.status.value,
            "rail": self.rail,
            "offer": self.offer,
            "verdict": self.verdict,
            "error": self.error.to_dict() if self.error else None,
        }
        if self.checkout is not None:
            out["checkout"] = self.checkout
        if self.alternatives:
            out["alternatives"] = [a.to_dict() for a in self.alternatives]
        return out

    def __repr__(self) -> str:
        return f"Quote({self.status.value}, rail={self.rail})"
