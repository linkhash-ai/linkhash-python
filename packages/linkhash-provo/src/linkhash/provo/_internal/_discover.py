"""Find which of your rails can pay a counterparty, without paying.

Reads the 402 a URL answers (x402, MPP) and a UCP business's profile. ACP and cards are offered on your say, since
nothing a merchant publishes says it takes them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from ..spec.names import Rail
from ._http import business_endpoint
from .picking._asking import _aprobe, _probe, _request
from .picking._cards import _attached
from .picking._marks import RAILS
from .picking._offers import RailOffer, offered_by

if TYPE_CHECKING:
    from .picking._marks import RailsGiven
    from .picking._offers import _Answered


def _profile_url(url: str) -> str:
    """Return where a UCP business publishes its profile: `/.well-known/ucp` at the URL's origin."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}/.well-known/ucp"


def _ucp_offer(profile: object, transport: str | None, business: str) -> dict | None:
    """Return the checkout endpoint and payment handlers a UCP profile offers over a transport, or None.

    The endpoint must be one Provo may call: over REST, on the business's own host; over MCP, any https URL. A
    profile that UCP's SDK can't read as a business profile counts as no offer, not an error.
    """
    from pydantic import ValidationError
    from ucp_sdk.models.schemas.profile import BusinessSchema

    try:
        ucp = BusinessSchema.model_validate(profile).ucp if isinstance(profile, dict) else None
    except ValidationError:
        ucp = None
    if ucp is None or "dev.ucp.shopping.checkout" not in (ucp.capabilities or {}):
        return None
    service = next((x for x in ucp.services.get("dev.ucp.shopping") or [] if x.transport == transport), None)
    if service is None or service.endpoint is None:
        return None
    endpoint = business_endpoint(str(service.endpoint), business, same_host=transport != "mcp")
    if endpoint is None:
        return None
    return {
        "transport": transport,
        "endpoint": endpoint,
        "handlers": [h.id for hs in ucp.payment_handlers.values() for h in hs],
    }


def _decide(
    attached: list[tuple[str, object, str | None]],
    response: _Answered | None,
    profile: object,
    url: str,
) -> list[RailOffer]:
    """Return the usable rails: a 402's in your order, else UCP first.

    When the URL answers 402, the rails it names. Otherwise UCP where the profile offers checkout, then ACP and cards
    on your say.
    """
    if response is not None and response.status_code == 402:
        offered = offered_by(response)
        return [
            RailOffer(rail=Rail(rail), client=client, evidence="402") for rail, client, _ in attached if rail in offered
        ]
    found = [
        RailOffer(rail=Rail.UCP, client=client, evidence="profile", detail=d)
        for rail, client, transport in attached
        if rail == "ucp" and (d := _ucp_offer(profile, transport, url)) is not None
    ]
    return found + [
        RailOffer(rail=rail, client=client, evidence="caller")
        for rail, client, _ in attached
        if rail in (Rail.ACP, Rail.CARD)
    ]


def discover(
    url: str,
    *,
    rails: RailsGiven,
    method: str = "GET",
    headers: dict | None = None,
    params: dict | None = None,
    json: object = None,
    data: object = None,
    timeout: float | None = None,
) -> list[RailOffer]:
    """Find which of your rails can pay the counterparty at `url`. Pays nothing and makes no receipt.

    Sends one unpaid request to `url` to see its 402, if any, and when you have a UCP client, reads the business's
    profile. ACP and card rails are offered on your say (`evidence="caller"`).

    Args:
        url: The counterparty's URL.
        rails: What `provo.setup()` returned, or clients you attached on any rail, sync or async. With rails from
            `setup()`, each offer's client is the rails, which pay with the option `offer.rail` names.
        method: The HTTP method of the unpaid request.
        headers: Headers to send.
        params: Query parameters.
        json: A JSON body.
        data: A form or raw body.
        timeout: Seconds to wait on each request. By default a requests client waits 60 seconds for the seller,
            and 30 for a UCP profile.

    Returns:
        The usable rails, each with its evidence: a 402's in your order, else UCP first, then ACP and cards. Empty
            when none of your rails can pay, or the URL asks for no payment.
    """
    via = rails
    request_options = _request(headers, params, json, data, timeout)
    import requests

    attached = _attached(via)
    like = next((client for rail, client, _ in attached if rail in RAILS), None)  # a 402 names x402, MPP
    response, _ = _probe(like, url, method, request_options)
    profile = None
    if any(rail == "ucp" for rail, _, _ in attached) and (response is None or response.status_code != 402):
        try:
            profile = requests.get(_profile_url(url), timeout=request_options.get("timeout", 30)).json()
        except (requests.RequestException, ValueError):
            profile = None  # not a UCP business, or unreachable
    return _decide(attached, response, profile, url)


async def adiscover(
    url: str,
    *,
    rails: RailsGiven,
    method: str = "GET",
    headers: dict | None = None,
    params: dict | None = None,
    json: object = None,
    data: object = None,
    timeout: float | None = None,
) -> list[RailOffer]:
    """Find which of your rails can pay the counterparty at `url`, as `discover()` does, with async requests.

    Args:
        url: The counterparty's URL.
        rails: What `provo.setup()` returned, or clients you attached on any rail, sync or async.
        method: The HTTP method of the unpaid request.
        headers: Headers to send.
        params: Query parameters.
        json: A JSON body.
        data: A form or raw body.
        timeout: Seconds to wait on each request.

    Returns:
        The usable rails, each with its evidence: a 402's in your order, else UCP first, then ACP and cards.
    """
    via = rails
    request_options = _request(headers, params, json, data, timeout)
    import httpx

    attached = _attached(via)
    like = next((client for rail, client, _ in attached if rail in RAILS), None)
    response, _ = await _aprobe(like, url, method, request_options)
    profile = None
    if any(rail == "ucp" for rail, _, _ in attached) and (response is None or response.status_code != 402):
        try:
            async with httpx.AsyncClient() as plain:
                profile = (await plain.get(_profile_url(url), timeout=request_options.get("timeout", 30))).json()
        except (httpx.HTTPError, ValueError):
            profile = None
    return _decide(attached, response, profile, url)
