"""What a merchant offers: the rails its 402 names, and the errors raised when none of your options is taken."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from linkhash.core.errors import LinkHashError

from ...spec.names import Rail

if TYPE_CHECKING:
    from collections.abc import Iterable

    import httpx
    import requests

    from .._replay import Answer


# The merchant's answer to an unpaid request: your client's response, or the Answer read from it
type _Answered = httpx.Response | requests.Response | Answer


@dataclass(frozen=True, kw_only=True)
class RailOffer:
    """A rail the counterparty can be paid over, through one of your clients or your rails from `provo.setup()`.

    Attributes:
        rail: The rail.
        client: The client, or the rails, that pays over it.
        evidence: Why the rail is offered. "402" means the seller's 402 names it. "profile" means the business's
            UCP profile offers checkout over this client's transport. "caller" means only you say so, since ACP and
            cards publish nothing to check.
        detail: What the evidence said. For UCP, the checkout's transport, its endpoint and the business's payment
            handlers.
    """

    rail: Rail
    client: object = field(repr=False)
    evidence: str
    detail: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "rail", Rail(self.rail))


_PAYMENT_CHALLENGE = re.compile(r"(?:^|,)\s*Payment\s", re.IGNORECASE)  # MPP's auth scheme (RFC 9110 challenges)


class NoRailOffered(LinkHashError):
    """Raised when the merchant takes none of the options given.

    Either its 402 names none of their rails, or each option was passed over for its own reason. Raised before
    anything is signed, so there is no receipt.

    Attributes:
        url: The merchant's URL.
        tried: The rails of the options given.
        offered: The rails the merchant's 402 does name.
        reasons: Each option passed over, and why.
    """

    def __init__(
        self, url: str, tried: Iterable[str], offered: Iterable[str], hint: str = "", reasons: Iterable[str] = ()
    ) -> None:
        self.url, self.tried, self.offered, self.reasons = url, list(tried), list(offered), list(reasons)
        if self.offered or not self.reasons:  # a 402 to go by
            speaks = ", ".join(self.offered) or "no rail Provo knows"
            said = f"{url} asks for payment over {speaks}; you gave: {', '.join(self.tried) or 'none'}"
            if self.reasons:
                said += " (" + "; ".join(self.reasons) + ")"
        else:  # each option was passed over for its own reason (a checkout never opened, say)
            said = f"{url} takes none of your options (" + "; ".join(self.reasons) + ")"
        super().__init__(f"{said} ({hint})" if hint else said)


class NotTaken(LinkHashError, ValueError):
    """Raised when the merchant doesn't take what this option pays with.

    For example, a credential step makes a Stripe token but the merchant's payment provider isn't Stripe. Raised
    before anything is issued. `provo.pay()` then moves on to your next option. A credential step of yours may raise
    it too.
    """


def offered_rails(response: httpx.Response | requests.Response | None) -> list[str]:
    """Return the payment rails a 402 reply offers, read from its headers and body.

    A `PAYMENT-REQUIRED` header or a body with `x402Version` and `accepts` means x402. A `WWW-Authenticate: Payment`
    challenge means MPP.

    Args:
        response: The merchant's reply, from httpx or requests, or None.

    Returns:
        The rails, such as `["x402", "mpp"]`. Empty for a reply that isn't a 402.
    """
    return offered_by(response)


def offered_by(response: _Answered | None) -> list[str]:
    """`offered_rails()`, for the library's own record of an answer too."""
    if response is None or getattr(response, "status_code", None) != 402:
        return []
    found = []
    headers = response.headers
    get_list = getattr(headers, "get_list", None)  # httpx's headers, and an Answer's
    if headers.get("PAYMENT-REQUIRED") or _x402_v1_body(response):
        found.append("x402")
    challenges = get_list("WWW-Authenticate") if get_list is not None else [headers.get("WWW-Authenticate") or ""]
    if any(_PAYMENT_CHALLENGE.search(c) for c in challenges):  # one header may carry several challenges
        found.append("mpp")
    return found


def _x402_v1_body(response: _Answered) -> bool:
    try:
        body = json.loads(response.content or b"null")
    except (ValueError, TypeError):
        return False
    return isinstance(body, dict) and "x402Version" in body and isinstance(body.get("accepts"), list)
