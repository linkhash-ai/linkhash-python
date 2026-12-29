"""Quote helpers every rail shares: transport errors and HTTP statuses as quotes, and a checkout's total as an offer."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..spec.outcome import ErrorCode
from ..spec.quote import Quote, QuoteStatus
from ..spec.receipt import offer_object
from ._checkout import _json
from .block._deciding import adeciding, deciding
from .block._payment import quote_verdict
from .block._state import current

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    import httpx

    from .block._block_state import BlockState

CLOSED = frozenset({"completed", "canceled", "expired"})


def network_code(e: BaseException) -> ErrorCode | None:
    """Return `timeout` or `rail_unavailable` for a requests or httpx transport error, else None."""
    try:
        import requests

        if isinstance(e, requests.Timeout):
            return ErrorCode.TIMEOUT
        if isinstance(e, requests.ConnectionError):
            return ErrorCode.RAIL_UNAVAILABLE
    except ImportError:
        pass
    try:
        import httpx

        if isinstance(e, httpx.TimeoutException):
            return ErrorCode.TIMEOUT
        if isinstance(e, httpx.TransportError):
            return ErrorCode.RAIL_UNAVAILABLE
    except ImportError:
        pass
    return None


def unreachable(rail: str, error: BaseException) -> Quote:
    """Return an unavailable quote for a transport error; re-raise any other error, which is a bug."""
    code = network_code(error)
    if code is None:
        raise error
    return Quote.unavailable(rail, code, str(error)[:256] or code.value)


def by_status(rail: str, status_code: int) -> Quote:
    """Return a quote for a reply that asked for no payment: free, or unavailable by its HTTP status."""
    if status_code < 400:
        return Quote(status=QuoteStatus.FREE, rail=rail)
    code = ErrorCode.RAIL_UNAVAILABLE if status_code >= 500 else ErrorCode.COUNTERPARTY_REJECTED
    return Quote.unavailable(rail, code, f"HTTP {status_code}")


def checkout_quote(
    rail: str,
    response: httpx.Response | None,
    error: BaseException | None,
    *,
    ready: str,
    offer_of: Callable[[dict, dict], dict | None],
    payee_of: Callable[[dict], dict] | None = None,
    checks: Callable[[BlockState, dict, str], tuple[str | None, bool]] | None = None,
    closing: Callable[[BlockState, dict], object] | None = None,
    unread: Callable[[dict], str | None] | None = None,
) -> Quote:
    """Return a quote from a checkout session the merchant returned over HTTP (ACP, UCP's REST binding).

    Its total is the offer when it is ready to pay; otherwise the quote is unavailable and says why.
    """
    if error is not None:
        return unreachable(rail, error)
    assert response is not None  # no error: the merchant answered
    url = str(response.request.url)  # the checkout's own URL, as a payment's receipt names it
    args = {"ready": ready, "offer_of": offer_of, "payee_of": payee_of, "checks": checks, "closing": closing}
    return checkout_terms(rail, response.status_code, _json(response), url, unread=unread, **args)


async def acheckout_quote(
    rail: str, response: httpx.Response | None, error: BaseException | None, **named: Any
) -> Quote:
    """Do what `checkout_quote()` does, awaiting the policies (for `aquote()`)."""
    if error is not None:
        return unreachable(rail, error)
    assert response is not None  # no error: the merchant answered
    url = str(response.request.url)
    return await acheckout_terms(rail, response.status_code, _json(response), url, **named)


def mcp_failed(rail: str, error: BaseException) -> Quote:
    """Return an unavailable quote for a failed MCP call; re-raise any other error.

    A transport failure is `timeout` or `rail_unavailable`; the business's JSON-RPC error is `counterparty_rejected`.
    """
    if network_code(error) is not None:
        return unreachable(rail, error)
    code = getattr(error, "code", None)
    if isinstance(code, int):
        return Quote.unavailable(rail, ErrorCode.COUNTERPARTY_REJECTED, f"MCP error {code}: {str(error)[:200]}")
    raise error


def checkout_terms(rail: str, status: int, body: Any, url: str, **named: Any) -> Quote:
    """Run `_terms()` with sync policies (for `quote()`)."""
    return deciding(_terms(rail, status, body, url, **named))


async def acheckout_terms(rail: str, status: int, body: Any, url: str, **named: Any) -> Quote:
    """Run `_terms()`, awaiting the policies (for `aquote()`)."""
    return await adeciding(_terms(rail, status, body, url, **named))


def _terms(
    rail: str,
    status: int,
    body: Any,
    url: str,
    *,
    ready: str,
    offer_of: Callable[[dict, dict], dict | None],
    payee_of: Callable[[dict], dict] | None = None,
    checks: Callable[[BlockState, dict, str], tuple[str | None, bool]] | None = None,
    closing: Callable[[BlockState, dict], object] | None = None,
    unread: Callable[[dict], str | None] | None = None,
) -> Generator[tuple[tuple[BlockState | None, dict], dict], str | None, Quote]:
    """Make a quote from a checkout session the merchant returned, as steps that `deciding()` runs.

    The total is the offer when the checkout is ready to pay; otherwise the quote is unavailable and says why. It is
    checked against the policies and then the user's mandate, without reserving, with the payee `payee_of` names,
    as complete would be. `url` is what a receipt names: the checkout's URL, or over MCP the business's. `checks`
    is what complete checks first, returning why it can't be paid (or None) and whether the mandate applies;
    `closing` is what complete checks once the policies and mandate allow it; `unread` says why the rail's SDK
    can't read the body as a checkout, or None.

    Yields what `authorize()` is called with, is sent its answer, and returns the quote.
    """
    if status >= 400 or not isinstance(body, dict):
        if status >= 400:
            return by_status(rail, status)
        return Quote.unavailable(rail, ErrorCode.COUNTERPARTY_REJECTED, "the merchant returned no checkout")
    if unread is not None and (why := unread(body)) is not None:
        return Quote.unavailable(rail, ErrorCode.COUNTERPARTY_REJECTED, why)
    stage = body.get("status")  # the checkout's own status
    if stage in CLOSED:
        return Quote.unavailable(rail, ErrorCode.COUNTERPARTY_REJECTED, f"the checkout is {stage}: open a new one")
    offer = offer_of(body, {})
    if stage != ready or offer is None:
        why = f"the checkout isn't ready to pay (status {stage})" if offer else "the checkout has no total yet"
        return Quote.unavailable(rail, ErrorCode.VALIDATION_FAILED, why)
    state = current()
    if state is not None:
        mandated = False
        if checks is not None:
            unpayable, mandated = checks(state, body, url)
            if unpayable is not None:  # complete wouldn't be sent: the quote says why, and keeps the offer
                return Quote.unsupported(rail, ErrorCode.VALIDATION_FAILED, unpayable, offer_object(offer, rail))
        instrument = {"id": rail, "type": rail}
        payee = payee_of(body) if payee_of else {}
        args = {"url": url, "offer": offer, "instrument": instrument, "mandated": mandated}
        refused = yield (state, offer["amount"]), {"rail": rail, **args, **payee}
        if refused is None and mandated and closing:
            closing(state, body)
    return Quote(
        status=QuoteStatus.OFFERED,
        rail=rail,
        offer=offer_object(offer, rail),
        verdict=quote_verdict(state) if state else None,
    )
