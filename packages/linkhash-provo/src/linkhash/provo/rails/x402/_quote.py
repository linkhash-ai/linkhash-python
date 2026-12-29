"""Quote through your x402 client: send the request unpaid, read the seller's 402, and stop before anything is signed
once your client has chosen the option it would pay.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from ..._internal._quote import by_status, unreachable
from ..._internal.block._payment import quote_verdict, quoting
from ...spec.models import UNREADABLE_PRICE
from ...spec.outcome import ErrorCode
from ...spec.quote import Quote, QuoteStatus
from ...spec.receipt import offer_object
from ._outcome import sdk_refusal

if TYPE_CHECKING:
    import httpx
    import requests

    from ..._internal.block._block_state import BlockState
    from ._common import HttpResponse
    from ._receipt import _Receipts

RAIL = "x402"


def quote(
    session: requests.Session,
    url: str,
    *,
    method: str = "GET",
    payee: dict | None = None,
    instrument: dict | None = None,
    **request_options: Any,
) -> Quote:
    """Ask what the seller at `url` charges, and what your policies say about it, without paying.

    The request goes as you'd send it, and the seller answers 402 with its terms. Your client picks the option it would
    pay, through its own spend controls and payment policies, and Provo stops before anything is signed. The offer is
    checked against the policies `session` was attached with, and nothing is reserved. Makes no receipt.

    Args:
        session: What `attach()` returned for an `x402ClientSync`.
        url: The seller's URL.
        method: The HTTP method.
        payee: Who is paid, as `{"id", "name", "website"}`, for a user's mandate to check.
        instrument: The payment instrument, for a user's mandate to check.
        **request_options: The request's other options, for example `headers`, `json` or `timeout`.

    Returns:
        The quote: offered, free, unsupported or unavailable.

    Raises:
        ValueError: The seller asked for payment, but no attached x402 client read it.
    """
    with quoting(payee=payee, instrument=instrument) as state:
        response = error = None
        try:
            response = session.request(method, url, **request_options)
        except Exception as e:
            error = e
    return _result(state, response, error)


async def aquote(
    http: httpx.AsyncClient,
    url: str,
    *,
    method: str = "GET",
    payee: dict | None = None,
    instrument: dict | None = None,
    **request_options: Any,
) -> Quote:
    """Ask what the seller at `url` charges, through an attached async client, without paying.

    Args:
        http: What `attach()` returned for an `x402Client`.
        url: The seller's URL.
        method: The HTTP method.
        payee: Who is paid, as `{"id", "name", "website"}`, for a user's mandate to check.
        instrument: The payment instrument, for a user's mandate to check.
        **request_options: The request's other options, for example `headers`, `json` or `timeout`.

    Returns:
        The quote, as `quote()` makes it.

    Raises:
        ValueError: The seller asked for payment, but no attached x402 client read it.
    """
    with quoting(payee=payee, instrument=instrument) as state:
        response = error = None
        try:
            response = await http.request(method, url, **request_options)
        except Exception as e:
            error = e
    return _result(state, response, error)


def _result(state: BlockState, response: HttpResponse | None, error: Exception | None) -> Quote:
    a = cast("_Receipts | None", state.owner)  # the x402 client that owns the block
    asked = state.quoted or state.refused or state.aborted or state.decisions
    if a is not None and asked:  # the seller asked for payment, and the client got as far as choosing
        req = state.requirements
        offer = offer_object(a.offer_of(req, state), RAIL) if req is not None else None
        aborted = state.aborted
        if aborted:
            if aborted.startswith("unknown token decimals") or aborted == UNREADABLE_PRICE:
                return Quote.unsupported(RAIL, ErrorCode.VALIDATION_FAILED, aborted, offer)
            raise RuntimeError(f"provo: {aborted}") from error
        if state.refused and not state.controls_denied:
            code, reason = sdk_refusal(state.refused)  # not a policy: the client can't pay these terms
            return Quote.unsupported(RAIL, code, reason, offer)
        return Quote(status=QuoteStatus.OFFERED, rail=RAIL, offer=offer, verdict=quote_verdict(state))
    if error is not None:
        return unreachable(RAIL, error)
    answered = cast("HttpResponse", response)  # no error, so the request was answered
    if answered.status_code == 402:
        raise ValueError("the seller asked for payment, but no attached x402 client read it: quote through attach()'s")
    return by_status(RAIL, answered.status_code)
