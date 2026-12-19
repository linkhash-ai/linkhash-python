"""`quote()`, `aquote()` and `aquote_mcp()`: read a UCP checkout's total now, and run the checks complete would.

Those checks are the business's signature and, under UCP's AP2 extension, the user's mandate."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..._adapters._quote import acheckout_quote, acheckout_terms, checkout_quote, mcp_failed
from ..._adapters._reply import mcp_object
from ..._adapters.block._deciding import deny
from ..._adapters.block._errors import MandateViolation
from ..._adapters.block._payment import quoting
from ._ap2 import checkout_jwt
from ._common import ATTACHMENT, RAIL, _payee
from ._models import unread
from ._outcome import _offer

if TYPE_CHECKING:
    from collections.abc import Callable

    import httpx

    from ..._adapters.block._block_state import BlockState
    from ..._adapters.picking._marks import McpSession
    from ...spec.quote import Quote


def quote(http: httpx.Client, session: str, *, payee: dict | None = None, instrument: dict | None = None) -> Quote:
    """Read a checkout's terms as they are now, and what your policies say about them, without paying.

    On UCP the checkout is the price, so this is the checkout you'd complete. Ready to pay (`ready_for_complete`),
    its total is the offer; closed or not ready, the quote is unavailable and says why. The quote runs what
    complete checks first: the business's signature, when its keys were given (unsigned or invalid makes the quote
    unsupported); your policies; and, inside a `mandate()` block for a checkout the business signed, the user's
    mandate. Nothing is sent or reserved, and no receipt is made.

    Args:
        http: The `httpx.Client` you attached.
        session: The checkout's id, or its URL.
        payee: The payee the user's mandate is checked against, as `{"id", "name", "website"}`, in place of the
            checkout's merchant.
        instrument: The instrument the user's mandate is checked against, in place of the rail's.

    Returns:
        The quote.
    """
    with quoting(payee=payee, instrument=instrument, asker=getattr(http, ATTACHMENT, None)):
        response = error = None
        try:
            response = http.get(_path(session))
        except Exception as e:
            error = e
        return checkout_quote(
            RAIL,
            response,
            error,
            ready=READY,
            offer_of=_offer,
            payee_of=_payee,
            checks=_checks(http),
            closing=_closing,
            unread=unread,
        )


async def aquote(
    http: httpx.AsyncClient, session: str, *, payee: dict | None = None, instrument: dict | None = None
) -> Quote:
    """Do what `quote()` does, through an attached `httpx.AsyncClient`.

    Args:
        http: The `httpx.AsyncClient` you attached.
        session: The checkout's id, or its URL.
        payee: As for `quote()`.
        instrument: As for `quote()`.

    Returns:
        The quote.
    """
    with quoting(payee=payee, instrument=instrument, asker=getattr(http, ATTACHMENT, None)):
        response = error = None
        try:
            response = await http.get(_path(session))
        except Exception as e:
            error = e
        return await acheckout_quote(
            RAIL,
            response,
            error,
            ready=READY,
            offer_of=_offer,
            payee_of=_payee,
            checks=_checks(http),
            closing=_closing,
            unread=unread,
        )


async def aquote_mcp(
    session: McpSession,
    checkout: str,
    *,
    ucp_agent: dict | None = None,
    payee: dict | None = None,
    instrument: dict | None = None,
) -> Quote:
    """Do what `quote()` does over UCP's MCP binding, reading the checkout with `get_checkout`.

    Whom the payment is to, for the policies, is the business the session was attached for
    (`attach_mcp(business=...)`).

    Args:
        session: The MCP session `attach_mcp()` returned.
        checkout: The checkout's id.
        ucp_agent: Your UCP-Agent, for example `{"profile": url}`, sent in the call's meta.
        payee: As for `quote()`.
        instrument: As for `quote()`.

    Returns:
        The quote.

    Raises:
        TypeError: `session` was not attached with `attach_mcp()`.
    """
    a = getattr(session, ATTACHMENT, None)
    if a is None or a.transport != "mcp":
        raise TypeError("pass the MCP session ucp.attach_mcp() returned")
    with quoting(payee=payee, instrument=instrument, asker=a):
        meta = {"ucp-agent": dict(ucp_agent)} if ucp_agent else {}
        try:
            result = await session.call_tool("get_checkout", {"meta": meta, "id": checkout})
        except Exception as e:
            return mcp_failed(RAIL, e)
        failed = getattr(result, "is_error", None) or getattr(result, "isError", None)
        body = mcp_object(result)
        args = {"ready": READY, "offer_of": _offer, "payee_of": _payee, "checks": _checks(session), "closing": _closing}
        args["unread"] = unread
        return await acheckout_terms(RAIL, 500 if failed else 200, body, a.business, **args)


READY = "ready_for_complete"


def _checks(
    client: httpx.Client | httpx.AsyncClient | McpSession,
) -> Callable[[BlockState, dict, str | None], tuple[str | None, bool]]:
    """Return the check complete runs before it's sent, for use in a quote.

    The check returns a refusal reason (or None) and whether the user's mandate decides too. With the business's
    keys given, it checks the signature on the checkout. A signed checkout with mandates open brings in the
    mandate: the policies decide first, then the mandate, then `_closing()`."""
    a = getattr(client, ATTACHMENT, None)

    def check(state: BlockState, checkout: dict, url: str | None) -> tuple[str | None, bool]:
        if a is None:
            return None, False
        keys = a.keys_now(state, url)
        signed = a.authorization_of(checkout, keys)
        if keys and signed is None:
            return (
                "merchant_authorization_missing: the business's keys were given, but the checkout isn't signed",
                False,
            )
        if keys and signed["verified"] is not True:
            return "merchant_authorization_invalid: the business's signature on the checkout didn't verify", False
        if signed is None or not state.mandates:  # unsigned: not under UCP's AP2 extension, so no mandate
            return None, False
        try:
            checkout_jwt(checkout)
        except ValueError as e:  # a signature Provo can't read: complete would refuse it too
            return f"merchant_authorization_invalid: {e}", False
        state.transaction_id = signed["hash"]  # what the payment mandate binds to, as at complete
        return None, True

    return check


def _closing(state: BlockState, checkout: dict) -> None:
    """Run AP2's checks of the open checkout mandate (its merchants and items), as complete would.

    Runs once the policies and the payment mandate allowed the checkout. The closed checkout mandate is never sent."""
    m = state.mandate
    if m is None:
        return
    try:
        m.close_checkout(checkout_jwt(checkout))
    except MandateViolation as e:
        deny(state, str(e), by="mandate")


def _path(session: str) -> str:
    return session if session.startswith(("http://", "https://")) else f"/checkout-sessions/{session}"
