"""Checkouts through `provo.pay()` and `provo.quote()`, on UCP (REST or MCP) and ACP.

One `payment()` block opens a checkout (`cart=`) or reads the one a quote opened (`checkout=`), gets the payment
credential from your step, and completes it, making one receipt at complete. Under UCP's AP2 extension, the agent
first closes the user's mandates and your step is given the payment mandate for your credential provider, as AP2's
flow orders it. The steps are written once, as a generator that `pay()` runs with sync clients and `apay()` with
async ones.
"""

from __future__ import annotations

import contextlib
import inspect
import logging
from typing import TYPE_CHECKING, Any, TypeGuard

from ..spec.names import Rail
from ._checkout import _json
from ._reply import Reply, http_reply, mcp_reply
from .picking._marks import check_before_credential

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Generator

    import httpx

    from ..spec.quote import Quote
    from ._options import CredentialStep
    from .picking._marks import McpSession

log = logging.getLogger("linkhash.provo")

CHECKOUT_RAILS = (Rail.UCP, Rail.ACP)
_PATHS = {"ucp": "checkout-sessions", "acp": "checkout_sessions"}


# ---- which client pays ----------------------------------------------------------------------


def checkout_client(clients: list, rail: str | None, *, sync: bool) -> tuple[str, object, str | None]:
    """Return `(rail, client, transport)` for a checkout: the first attached UCP or ACP client (`rail` picks one)."""
    from .picking._marks import _MARK

    if rail is not None and rail not in CHECKOUT_RAILS:
        raise ValueError(f"rail: a checkout pays over ucp or acp, not {rail!r}")
    found = []
    for client in clients:
        mark = getattr(client, _MARK, None)
        if mark is None:
            raise TypeError(f"rails: {type(client).__name__} isn't a client Provo attached: what attach() returned")
        r, is_sync, transport = mark
        if r in CHECKOUT_RAILS and (rail is None or r == rail):
            found.append((r, client, transport, is_sync))
    if not found:
        wanted = rail or "ucp or acp"
        raise ValueError(f"rails: a checkout needs a {wanted} client (ucp.attach, ucp.attach_mcp, acp.attach)")
    r, client, transport, is_sync = found[0]
    if is_sync != sync:
        use = "provo.pay / provo.quote" if is_sync else "await provo.apay / provo.aquote"
        raise TypeError(f"rails: the {r} client is {'sync' if is_sync else 'async'}: use {use}")
    return r, client, transport


def checkout_id(checkout: str | Quote | None) -> str:
    """Return the id of the checkout to read again and pay, given its id or the quote that opened it."""
    from ..spec.quote import Quote

    if isinstance(checkout, Quote):
        found = checkout.checkout or (checkout.offer or {}).get("offerRef")
        if not found:
            raise ValueError("checkout: this quote opened no checkout to pay")
        return str(found)
    if not isinstance(checkout, str) or not checkout:
        raise TypeError("checkout: the checkout's id, or the quote that opened it")
    return checkout


# ---- the steps --------------------------------------------------------------------------------


def steps(
    rail: str,
    client: httpx.Client | httpx.AsyncClient | McpSession,
    cart: dict | None,
    checkout: str | None,
    mandated: bool,
    credential_provider: str | None = None,
    takes_mandate: bool = False,
) -> Generator[tuple, Any, dict | None]:
    """Run a checkout's steps as a generator, yielding each call to make and receiving its result.

    It yields `("create", cart)`, `("get", id)`, `("mandates", client, checkout, credential_provider)`,
    `("credential", checkout, payment_mandate or None)` and `("complete", id, body)`, and is sent back each result
    (the checkout as a dict, or for mandates both closed mandates). It returns the checkout complete returned, or
    None when there is nothing to complete.

    Args:
        mandated: Whether the user's mandates are open.
        credential_provider: Whom the payment mandate is for.
        takes_mandate: Whether the credential step accepts the payment mandate.
    """
    c = yield ("get", checkout) if checkout else ("create", cart)
    if not opened(c, rail):
        return None  # the business didn't open (or doesn't have) a checkout to pay: nothing was attempted
    check_before_credential(client, c)  # the rail's own cap, at the checkout's total: before anything is issued
    if rail == "acp":
        payment_data = yield ("credential", c)
        return (yield ("complete", c["id"], {"payment_data": payment_data}))
    instrument = _selected(c) or _selected(cart)
    if instrument is None:
        raise ValueError("cart: put the instrument you pay with in payment.instruments (UCP prices by it)")
    signed = (c.get("ap2") or {}).get("merchant_authorization")
    paying = {k: v for k, v in instrument.items() if k != "credential"}
    if signed and not mandated:  # UCP's AP2 extension, and no mandate: no credential is asked for, and the attached
        # client refuses this complete before it's sent, recording why (ucp.MandateRequired)
        return (yield ("complete", c["id"], {"payment": {"instruments": [paying]}}))
    closed = None
    if signed:  # UCP's AP2 extension: the user's mandates, decided and closed before the credential is asked for
        if not credential_provider:
            raise ValueError(NO_CREDENTIAL_PROVIDER)
        if not takes_mandate:
            raise TypeError(STEP_TAKES_NO_MANDATE)
        _name_stripe_profile(c)  # decided now, before the credential: the offer names whom a token would pay
        closed = yield ("mandates", client, c, credential_provider)
    credential = yield ("credential", c, closed["payment_mandate"] if closed is not None else None)
    if not isinstance(credential, dict):
        raise TypeError("credential: your step returns the instrument's credential, as a dict")
    body: dict = {"payment": {"instruments": [{**paying, "credential": credential}]}}
    if closed is not None:
        body["ap2"] = {"checkout_mandate": closed["checkout_mandate"]}
    return (yield ("complete", c["id"], body))


def _name_stripe_profile(c: dict) -> None:
    """Put the business's Stripe profile on the offer now, under AP2, where the payment is decided before the
    credential is requested.

    A vault issues a token only to the profile the approved offer names. A checkout that takes no Stripe token
    leaves the offer unchanged.
    """
    from ..rails.ucp._credential import business_profile
    from .block._state import current

    state = current()
    if state is None:
        return
    with contextlib.suppress(ValueError):  # no Stripe handler, or several: nothing to name
        state.stripe_profile = business_profile(c)


NO_CREDENTIAL_PROVIDER = (
    "the business signs its checkouts (UCP's AP2 extension), so the payment mandate goes to your credential "
    "provider, which checks it before it issues the payment token (AP2): name it, provo.ucp(..., "
    "credential_provider=...)"
)
STEP_TAKES_NO_MANDATE = (
    "the business signs its checkouts (UCP's AP2 extension), so your credential step is given the payment mandate "
    "too, credential(checkout, payment_mandate), for your credential provider, which checks it before it issues the "
    "payment token that carries it (AP2); this step takes the checkout alone, as UCP's tokenizer and Stripe's shared "
    "payment token do, and neither can carry a mandate: give one of your own that asks your AP2 credential provider"
)


def takes_mandate(step: CredentialStep) -> bool:
    """Return whether your credential step accepts the payment mandate: `credential(checkout, payment_mandate)`."""
    try:
        params = inspect.signature(step).parameters.values()
    except (TypeError, ValueError):  # a callable with no signature Python can read: try it
        return True
    positional = [p for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    return any(p.kind is p.VAR_POSITIONAL for p in params) or len(positional) >= 2


def opened(c: object, rail: str) -> TypeGuard[dict]:
    """Return whether `c` is a checkout the business opened that is still payable (on UCP, one UCP's SDK reads)."""
    if not isinstance(c, dict) or not c.get("id"):
        return False
    if rail == "ucp":
        from ..rails import ucp

        if ucp.read_checkout(c)[0] is None:
            return False
        return (c.get("ucp") or {}).get("status", "success") == "success" and c.get("status") not in ("canceled",)
    return c.get("status") not in ("canceled", "completed", "expired")


def _selected(c: dict | None) -> dict | None:
    """Return the instrument a UCP checkout or cart pays with: the selected one, else its only one."""
    instruments = ((c or {}).get("payment") or {}).get("instruments") or []
    instruments = [i for i in instruments if isinstance(i, dict)]
    chosen = [i for i in instruments if i.get("selected")]
    return chosen[0] if chosen else (instruments[0] if len(instruments) == 1 else None)


# ---- running them -----------------------------------------------------------------------------


class Run:
    """What the last call returned, as `p.response`, `p.error` and `p.checkout` show it."""

    def __init__(self) -> None:
        self.response: Reply = Reply()  # the last reply: an httpx one (REST), or an MCP tool's result
        self.checkout: dict | None = None
        self.error: Exception | None = None


def run(
    gen: Generator[tuple, Any, dict | None],
    call: Callable[[tuple], tuple[Reply, Any]],
    credential: CredentialStep | None,
    run_state: Run,
) -> dict | None:
    """Drive the steps with sync calls; `call(op)` makes one."""
    sent = None
    try:
        while True:
            op = gen.send(sent)
            if op[0] == "credential":
                sent = _credential(credential, *op[1:])
            elif op[0] == "mandates":
                from ..rails import ucp

                sent = ucp.mandates(op[1], op[2], credential_provider=op[3])
            else:
                run_state.response, sent = call(op)
                run_state.checkout = sent
    except StopIteration as done:
        return done.value


async def arun(
    gen: Generator[tuple, Any, dict | None],
    call: Callable[[tuple], Awaitable[tuple[Reply, Any]]],
    credential: CredentialStep | None,
    run_state: Run,
) -> dict | None:
    """Drive the steps with async calls (and an async or sync credential step)."""
    sent = None
    try:
        while True:
            op = gen.send(sent)
            if op[0] == "credential":
                sent = _credential(credential, *op[1:])
                if inspect.isawaitable(sent):
                    sent = await sent
            elif op[0] == "mandates":  # the policies awaited: the loop is held for no engine's answer
                from ..rails import ucp

                sent = await ucp.amandates(op[1], op[2], credential_provider=op[3])
            else:
                run_state.response, sent = await call(op)
                run_state.checkout = sent
    except StopIteration as done:
        return done.value


def _credential(
    credential: CredentialStep | None, checkout: dict, payment_mandate: object = None
) -> dict | Awaitable[dict]:
    """Call your credential step with the checkout, and under UCP's AP2 extension the payment mandate."""
    if credential is None:
        raise TypeError("credential: your step that gets the payment credential for this checkout (it's given it)")
    return credential(checkout) if payment_mandate is None else credential(checkout, payment_mandate)


def rest_calls(
    rail: str, http: httpx.Client, url: str, profile: str | None, options: dict
) -> Callable[[tuple], tuple[Reply, Any]]:
    """Return a REST binding's calls through your httpx.Client, each returning (the reply, the checkout as a dict).

    `options` are httpx's per-request options, such as `timeout=`.
    """
    base, sessions = url.rstrip("/"), _PATHS[rail]
    headers = _agent(rail, http, profile)

    def call(op: tuple) -> tuple[Reply, Any]:
        if op[0] == "create":
            r = http.post(f"{base}/{sessions}", json=op[1], headers=headers, **options)
        elif op[0] == "get":
            r = http.get(f"{base}/{sessions}/{op[1]}", headers=headers, **options)
        else:
            r = http.post(f"{base}/{sessions}/{op[1]}/complete", json=op[2], headers=headers, **options)
        return http_reply(r), _json(r)

    return call


def arest_calls(
    rail: str, http: httpx.AsyncClient, url: str, profile: str | None, options: dict
) -> Callable[[tuple], Awaitable[tuple[Reply, Any]]]:
    """Return `rest_calls()` through your httpx.AsyncClient."""
    base, sessions = url.rstrip("/"), _PATHS[rail]
    headers = _agent(rail, http, profile)

    async def call(op: tuple) -> tuple[Reply, Any]:
        if op[0] == "create":
            r = await http.post(f"{base}/{sessions}", json=op[1], headers=headers, **options)
        elif op[0] == "get":
            r = await http.get(f"{base}/{sessions}/{op[1]}", headers=headers, **options)
        else:
            r = await http.post(f"{base}/{sessions}/{op[1]}/complete", json=op[2], headers=headers, **options)
        return http_reply(r), _json(r)

    return call


def mcp_calls(session: McpSession, profile: str | None) -> Callable[[tuple], Awaitable[tuple[Reply, dict | None]]]:
    """Return UCP's MCP binding calls through your MCP session, each returning (the tool's result, its checkout)."""
    meta = {"ucp-agent": {"profile": profile}} if profile else {}

    async def call(op: tuple) -> tuple[Reply, dict | None]:
        if op[0] == "create":
            result = await session.call_tool("create_checkout", {"meta": meta, "checkout": op[1]})
        elif op[0] == "get":
            result = await session.call_tool("get_checkout", {"meta": meta, "id": op[1]})
        else:
            result = await session.call_tool("complete_checkout", {"meta": dict(meta), "id": op[1], "checkout": op[2]})
        body = getattr(result, "structured_content", None) or getattr(result, "structuredContent", None)
        return mcp_reply(result), body if isinstance(body, dict) else None

    return call


def _agent(rail: str, http: httpx.Client | httpx.AsyncClient, profile: str | None) -> dict:
    """Return the `UCP-Agent` header naming your platform's profile, unless your client already sends one."""
    if rail != "ucp" or not profile or "UCP-Agent" in getattr(http, "headers", {}):
        return {}
    return {"UCP-Agent": f'profile="{profile}"'}


def checkout_url(rail: str, url: str, checkout: str) -> str:
    return f"{url.rstrip('/')}/{_PATHS[rail]}/{checkout}"


# ---- the protocols' own credential steps ------------------------------------------------------


def amount_cap(total: int | None, limit: int | None) -> int | None:
    """Return the most a credential may charge, in minor units: the checkout's total, or less when you cap it."""
    if total is None:
        return limit
    return total if limit is None else min(total, limit)


def warn_sending_a_card(step: str, to: str) -> None:
    """Warn that a step is sending a card's number to a merchant's provider.

    Provo can't tell from a card number whether the card is locked to a merchant (docs/rails/cards.md).
    """
    log.warning(
        "%s sends a card's details to %s: Provo can't tell whether the card is locked to a merchant, so whoever "
        "gets them may charge it anywhere, up to its limit. Lock it to this merchant first (the developer guide, "
        "docs/rails/cards.md).",
        step,
        to,
    )
