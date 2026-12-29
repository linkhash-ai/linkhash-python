"""Credential steps for `provo.pay()`'s ACP checkouts: ask a payment provider for a token allowed to charge the
checkout session once, at most its total.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, TypeGuard, cast

from ..._internal._checkout import total
from ..._internal._checkouts import amount_cap, warn_sending_a_card
from ._common import ATTACHMENT

if TYPE_CHECKING:
    from collections.abc import Generator

    import httpx

    from ..._internal._options import CredentialStep
    from ..._internal._spt import TokenIssuer


def delegate_payment(
    http: httpx.Client | httpx.AsyncClient,
    url: str = "/agentic_commerce/delegate_payment",
    *,
    payment_method: dict,
    merchant_id: str,
    limit: int | None = None,
    expires_in: int = 900,
    payment_data: dict | None = None,
    headers: dict | None = None,
    **fields: Any,
) -> CredentialStep:
    """Make a credential step that asks your payment provider's `delegate_payment` for a token.

    Use it as `provo.pay(..., options=provo.acp(cart=..., credential=acp.delegate_payment(...)))`.
    The token may charge this checkout session once
    (a `one_time` allowance for `merchant_id`), at most its total. Send the request through a client attached with
    `acp.attach()`, so the allowance becomes the receipt's `intent.maxMoney`. A card's details are sent with a warning
    in the log, since Provo can't tell from them whether the card is locked to a merchant. The step is sync or async,
    as `http` is.

    Args:
        http: Your provider's client, an `httpx.Client` or `httpx.AsyncClient` attached with `acp.attach()`.
        url: The provider's `delegate_payment` endpoint.
        payment_method: The card or other method to delegate, as your provider takes it.
        merchant_id: The merchant the allowance is for.
        limit: A lower cap than the session's total, in minor units.
        expires_in: How long the token lasts, in seconds.
        payment_data: Other fields for `complete`'s `payment_data`. ACP requires `handler_id` there: give it when the
            session has several payment handlers. A session's only handler is named for you.
        headers: Headers for the request, for example your provider's API key.
        **fields: The request's other fields, for example `billing_address`.

    Returns:
        A credential step. It returns `complete`'s `payment_data`, with the token as the instrument's credential (an
        `spt`).
    """

    def request(session: dict) -> dict:
        if payment_method.get("type", "card") == "card":
            warn_sending_a_card("acp.delegate_payment", "the merchant's payment provider")
        expires = (datetime.now(UTC) + timedelta(seconds=expires_in)).strftime("%Y-%m-%dT%H:%M:%SZ")
        allowance = {
            "reason": "one_time",
            "max_amount": amount_cap(total(session), limit),
            "currency": session.get("currency"),
            "checkout_session_id": session["id"],
            "merchant_id": merchant_id,
            "expires_at": expires,
        }
        return {**fields, "payment_method": payment_method, "allowance": allowance}

    def answer(r: httpx.Response, session: dict) -> dict:
        r.raise_for_status()
        credential = {"type": "spt", "token": r.json()["id"]}
        instrument = {"type": payment_method.get("type", "card"), "credential": credential}
        return {**_handler_id(session), **(payment_data or {}), "instrument": instrument}

    if _is_async(http):

        async def astep(session: dict) -> dict:
            return answer(await http.post(url, json=request(session), headers=headers), session)

        return astep

    def step(session: dict) -> dict:
        return answer(cast("httpx.Client", http).post(url, json=request(session), headers=headers), session)

    return step


def _is_async(http: object) -> TypeGuard[httpx.AsyncClient]:
    import httpx

    return isinstance(http, httpx.AsyncClient)


STRIPE = "stripe"  # Stripe's psp, as ACP's payment handlers name it


def providers(session: dict) -> list[str]:
    """Return the merchant's payment providers, as its checkout session names them, in its order.

    They are read from `capabilities.payment.handlers` (ACP 2026-04-17): each handler names the provider (`psp`) whose
    `delegate_payment` the agent calls for it.

    Args:
        session: The checkout session.

    Returns:
        The providers' names; empty when the session names none.
    """
    named = [h.get("psp") for h in _handlers(session)]
    return list(dict.fromkeys(p for p in named if isinstance(p, str) and p))


def _handlers(session: dict) -> list[dict]:
    payment = (session.get("capabilities") or {}).get("payment") or {}
    handlers = payment.get("handlers") if isinstance(payment, dict) else None
    return [h for h in handlers if isinstance(h, dict)] if isinstance(handlers, list) else []


def _handler_id(session: dict, psp: str | None = None) -> dict:
    """Return `{"handler_id": …}`, which ACP requires in `payment_data`, when the session leaves no choice of payment
    handler (among `psp`'s, if given), else {}."""
    found = [h.get("id") for h in _handlers(session) if psp is None or str(h.get("psp")).lower() == psp]
    return {"handler_id": found[0]} if len(found) == 1 and isinstance(found[0], str) else {}


def _stripe_pays(session: dict) -> None:
    """Raise `NotTaken` unless a Stripe token can pay this merchant.

    A Stripe token pays only a merchant whose providers include Stripe, or one that names none. The merchant's choice
    comes first, so `provo.pay()` moves to your next option before anything is issued.
    """
    from ..._internal.picking._offers import NotTaken

    named = providers(session)
    if named and STRIPE not in (p.lower() for p in named):
        raise NotTaken(
            f"the merchant's payment provider is {', '.join(named)}, not Stripe (its checkout session's "
            "capabilities.payment.handlers): a Stripe token can't pay it, so pay through its provider with a "
            "credential step of yours (credential=acp.delegate_payment(...))"
        )


def issue_shared_payment_token(
    client: httpx.Client | httpx.AsyncClient,
    *,
    key: str | TokenIssuer,
    payment_method: str,
    merchant: str,
    limit: int | None = None,
    expires_in: int = 900,
    payment_data: dict | None = None,
    base_url: str | None = None,
) -> CredentialStep:
    """Make a credential step that issues a Stripe shared payment token for the checkout.

    Use it as `provo.pay(..., options=provo.acp(cart=..., credential=acp.issue_shared_payment_token(...)))`, with
    Stripe as the payment provider. The
    agent's Stripe account issues the token from `payment_method` to `merchant`, for at most the checkout session's
    total. The policies `client` was attached with decide that allowance before the token is issued, and it becomes the
    receipt's `intent.maxMoney`. The merchant charges the token once: one charge uses it up, even below its limit. The
    step is sync or async, as `client` is.

    If the session's payment handlers name providers and none is Stripe, the step raises `NotTaken` (a ValueError)
    before anything is issued. Pay such a merchant through its provider with `delegate_payment()`.

    Args:
        client: The client you attached with `acp.attach()` and pay the session through.
        key: The agent's Stripe secret key, or a vault that issues the token itself
            (`provo.vault(url=...).stripe_tokens(...)`).
        payment_method: A PaymentMethod on the agent's Stripe account (`"pm_..."`).
        merchant: The merchant's Stripe profile (`"profile_..."`), which the token is issued to.
        limit: A lower cap than the session's total, in minor units.
        expires_in: How long the token lasts, in seconds.
        payment_data: Other fields for `complete`'s `payment_data`. ACP requires `handler_id` there: the session's
            handler that is Stripe's is named for you, unless it has several.
        base_url: Another base URL for Stripe's API, for example a stand-in's.

    Returns:
        A credential step. It returns `complete`'s `payment_data`, with the token as the instrument's credential (an
        `spt`).

    Raises:
        TypeError: `client` isn't attached, or another argument is of the wrong kind.
        ImportError: Stripe's SDK isn't installed.
    """
    from ..._internal import _spt
    from ..._internal.block._deciding import adeciding, deciding
    from ..._internal.block._state import current

    a = getattr(client, ATTACHMENT, None)
    if a is None:
        raise TypeError("client: the client you attached (acp.attach), that pays the checkout session")
    _spt.check(key, payment_method, expires_in, where="acp.issue_shared_payment_token")
    _spt.check_base_url(base_url, "acp.issue_shared_payment_token")
    _spt.check_sdk("acp.issue_shared_payment_token")
    if not isinstance(merchant, str) or not merchant.startswith("profile_"):
        raise TypeError("merchant: the merchant's Stripe profile (profile_...), which its token is issued to")

    def request(session: dict) -> Generator[Any, Any, tuple[dict, str | None]]:
        # steps, as deciding() runs: the sync step asks the policies as it goes, the async one awaits them
        _stripe_pays(session)  # the merchant's provider first: nothing is issued to a merchant Stripe can't pay
        cap, currency = amount_cap(total(session), limit), session.get("currency")
        if cap is None or not currency:
            raise ValueError("the checkout session has no total to limit its token to")
        at, expires = _spt.expiry(expires_in)
        allowance = {
            "reason": "one_time",
            "max_amount": cap,
            "currency": currency,
            "checkout_session_id": session["id"],
            "merchant_id": merchant,
            "expires_at": expires,
        }
        state = current()
        if state is not None:  # decided before it's issued, and recorded, as delegate_payment's request is
            yield from a.allowance_steps(state, allowance, {"type": "card"})
        metadata = {"acp_checkout_session": session["id"]}
        fields = _spt.params(
            payment_method=payment_method,
            seller=merchant,
            max_minor=cap,
            currency=currency,
            expires_at=at,
            metadata=metadata,
        )
        return fields, (_spt.idempotency_key(state.key, fields) if state is not None else None)

    def answer(token: str, session: dict) -> dict:
        instrument = {"type": "card", "credential": {"type": "spt", "token": token}}
        return {**_handler_id(session, STRIPE), **(payment_data or {}), "instrument": instrument}

    if _is_async(client):

        async def astep(session: dict) -> dict:
            return answer(await _spt.aissue(key, *await adeciding(request(session)), base_url), session)

        return astep

    def step(session: dict) -> dict:
        return answer(_spt.issue(key, *deciding(request(session)), base_url), session)

    return step
