"""Quote an ACP checkout session: its total, as the merchant states it now."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..._adapters._quote import acheckout_quote, checkout_quote
from ..._adapters.block._payment import quoting
from ._common import ATTACHMENT, RAIL
from ._outcome import _offer

if TYPE_CHECKING:
    import httpx

    from ...spec.quote import Quote


def quote(http: httpx.Client, session: str, *, payee: dict | None = None, instrument: dict | None = None) -> Quote:
    """Fetch a checkout session's terms and ask your policies about them, without paying.

    On ACP the session is the price, so this is the session you'll complete. A session ready for payment gives an
    offer at its total; a closed or unready one gives an unavailable quote that says why. The total is checked against
    the policies `http` was attached with, and nothing is reserved. Makes no receipt.

    Args:
        http: The `httpx.Client` you attached.
        session: The session's id or URL.
        payee: Who is paid, as `{"id", "name", "website"}`, for a user's mandate to check.
        instrument: The payment instrument, for a user's mandate to check.

    Returns:
        The quote.
    """
    with quoting(payee=payee, instrument=instrument, asker=getattr(http, ATTACHMENT, None)):
        response = error = None
        try:
            response = http.get(_path(session))
        except Exception as e:
            error = e
        return checkout_quote(RAIL, response, error, ready="ready_for_payment", offer_of=_offer)


async def aquote(
    http: httpx.AsyncClient, session: str, *, payee: dict | None = None, instrument: dict | None = None
) -> Quote:
    """Fetch a checkout session's terms and ask your policies about them, through an attached async client.

    Args:
        http: The `httpx.AsyncClient` you attached.
        session: The session's id or URL.
        payee: Who is paid, as `{"id", "name", "website"}`, for a user's mandate to check.
        instrument: The payment instrument, for a user's mandate to check.

    Returns:
        The quote, as `quote()` makes it.
    """
    with quoting(payee=payee, instrument=instrument, asker=getattr(http, ATTACHMENT, None)):
        response = error = None
        try:
            response = await http.get(_path(session))
        except Exception as e:
            error = e
        return await acheckout_quote(RAIL, response, error, ready="ready_for_payment", offer_of=_offer)


def _path(session: str) -> str:
    return session if session.startswith(("http://", "https://")) else f"/checkout_sessions/{session}"
