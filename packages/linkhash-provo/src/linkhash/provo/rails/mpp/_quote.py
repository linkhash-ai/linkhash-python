"""`aquote()`: ask an MPP seller's price through pympp, stopping before a credential is made."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from ..._adapters._quote import by_status, unreachable
from ..._adapters.block._deciding import decide, local_decision
from ..._adapters.block._payment import quote_verdict, quoting
from ...spec.outcome import ErrorCode
from ...spec.quote import Quote, QuoteStatus
from ...spec.receipt import offer_object
from ._common import RAIL
from ._outcome import refusal

if TYPE_CHECKING:
    import httpx

    from ._common import Tokens


async def aquote(
    http: httpx.AsyncClient,
    url: str,
    *,
    method: str = "GET",
    payee: dict | None = None,
    instrument: dict | None = None,
    **request_options: Any,
) -> Quote:
    """Ask what the seller at `url` charges, and what your policies say, without paying.

    The request goes out unpaid. The seller answers 402 with its challenges, your methods choose the one they'd
    pay (by their own limits), and Provo stops before a credential is made. The offer is checked against the
    policies `http` was attached with, but nothing is reserved and no receipt is made.

    Args:
        http: The `httpx.AsyncClient` that `attach()` returned.
        url: The seller's URL.
        method: The HTTP method of the request.
        payee: The payee the user's mandate is checked against, as `{"id", "name", "website"}`, in place of the
            one the challenge names.
        instrument: The instrument the user's mandate is checked against, in place of the rail's.
        **request_options: Passed to `http.request()`.

    Returns:
        The quote: offered, unsupported, or unavailable with the reason.

    Raises:
        ValueError: The seller asked for payment but no attached MPP client read the challenge.
    """
    with quoting(payee=payee, instrument=instrument) as state:
        response = error = None
        try:
            response = await http.request(method, url, **request_options)
        except Exception as e:
            error = e
    a = cast("Tokens | None", state.owner)  # what pays an MPP challenge reads its amount
    if a is not None and state.challenge is not None:
        offer = offer_object(a.offer_of(state.challenge), RAIL)
        if state.aborted:
            return Quote.unsupported(RAIL, ErrorCode.VALIDATION_FAILED, state.aborted, offer)
        if not state.quoted and not state.denied and state.failure is not None:
            code, reason = refusal(state.failure)  # pympp turned it away when choosing a challenge
            if code is not ErrorCode.POLICY_DENIED:
                return Quote.unsupported(RAIL, code, reason, offer)
            decide(state, local_decision("deny", [reason]))  # pympp's own limits
        return Quote(status=QuoteStatus.OFFERED, rail=RAIL, offer=offer, verdict=quote_verdict(state))
    if response is None:  # the request failed: error says how
        return unreachable(RAIL, cast("Exception", error))
    if response.status_code == 402:
        raise ValueError("the seller asked for payment, but no attached MPP client read it: quote through attach()'s")
    return by_status(RAIL, response.status_code)
