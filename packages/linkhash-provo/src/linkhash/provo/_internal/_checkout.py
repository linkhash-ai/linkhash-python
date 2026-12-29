"""Helpers the checkout rails (ACP, UCP) share: watching an httpx client, reading replies, and unknown outcomes."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from linkhash.core.times import parse_rfc3339

from ..spec.outcome import ErrorCode, Outcome, Stage
from .block._deciding import adeciding, deciding
from .block._refusing import unknown

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    import httpx

    from .block._block_state import BlockState


def watch(
    http: httpx.Client | httpx.AsyncClient,
    on_request: Callable[[httpx.Request], Generator[Any, Any, Any]],
    on_response: Callable[[httpx.Response], object],
    wants_body: Callable[[httpx.Response], object],
) -> None:
    """Add Provo's event hooks to a checkout rail's httpx client, sync or async.

    `on_request(request)` runs before each request as the rail's steps (a generator, as `deciding()` runs); the async
    client awaits the policies, so a slow policy engine doesn't block the event loop. `on_response(response)` runs
    after each reply, with its body read first when `wants_body(response)`.
    """
    import httpx

    if isinstance(http, httpx.AsyncClient):

        async def request_hook(request: httpx.Request) -> None:
            await adeciding(on_request(request))

        async def response_hook(response: httpx.Response) -> None:
            if wants_body(response):
                await response.aread()
            on_response(response)

        hooks = request_hook, response_hook
    elif isinstance(http, httpx.Client):

        def sync_request_hook(request: httpx.Request) -> None:
            deciding(on_request(request))

        def sync_response_hook(response: httpx.Response) -> None:
            if wants_body(response):
                response.read()
            on_response(response)

        hooks = sync_request_hook, sync_response_hook
    else:
        raise TypeError("pass an httpx.Client or httpx.AsyncClient")
    http.event_hooks["request"] = [*http.event_hooks.get("request", []), hooks[0]]
    http.event_hooks["response"] = [*http.event_hooks.get("response", []), hooks[1]]


def _when(value: object) -> datetime | None:
    try:
        return parse_rfc3339(str(value)) if value else None
    except ValueError:
        return None


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except (ValueError, UnicodeDecodeError):
        return None


def total(session: dict) -> int | None:
    """Return a checkout's total in minor units, from the `{type: "total", amount}` entry of its totals, or None when
    there is none, or it is below zero."""
    totals = session.get("totals")
    if isinstance(totals, list):
        for t in totals:
            if isinstance(t, dict) and t.get("type") == "total" and isinstance(t.get("amount"), int):
                return t["amount"] if t["amount"] >= 0 else None
    return None


_MOST_CHARACTERS = 64  # of a currency's name, or a time


def currency(session: dict) -> str | None:
    """Return the currency a checkout names, or None when it names none that can be read."""
    named = session.get("currency")
    return named if isinstance(named, str) and 0 < len(named) <= _MOST_CHARACTERS else None


def expiry(session: dict) -> str | None:
    """Return when a checkout says it expires, as written, or None when that can't be read."""
    written = session.get("expires_at")
    return written if isinstance(written, str) and len(written) <= _MOST_CHARACTERS else None


def agreed(state: BlockState, offer: dict | None) -> dict | None:
    """Return the offer a checkout is held to: the one its payment was decided on, when a later answer names another
    currency than it, since that answer would take the payment out of the limits it was decided under."""
    decided = (state.decided or {}).get("offer")
    if offer is None or not decided or not decided.get("amount"):
        return offer
    return offer if in_offer_s_currency(offer["amount"], decided) else decided


def in_offer_s_currency(amount: dict | None, offer: dict | None) -> dict | None:
    """Return the amount, or None when it is in another currency than the offer's."""
    offered = (offer or {}).get("amount")
    return None if amount and offered and amount["currency"] != offered["currency"] else amount


def unreachable() -> tuple:
    """Return the errors an httpx call raises when the merchant can't be reached or doesn't answer."""
    import httpx

    return (OSError, httpx.RequestError)


def unsent(error: BaseException | None, request: httpx.Request | None) -> bool:
    """Return whether the error that ended the block shows the complete request never left (no connection opened)."""
    import httpx

    if request is None or not isinstance(
        error,
        (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ProxyError, httpx.UnsupportedProtocol),
    ):
        return False
    try:
        return error.request is request
    except RuntimeError:  # raised without its request: it could be any call's
        return False


def _unknown(code: ErrorCode, message: str, ref: str | None = None) -> Outcome:
    """Return `settlement_unknown`, since complete went out and may have charged."""
    return unknown(code, Stage.SUBMIT, message, ref)
