"""Credential steps for `provo.pay()`'s UCP checkouts: a payment token bound to the checkout and limited to its total.

`tokenize()` asks your payment handler's tokenizer; `issue_shared_payment_token()` issues a Stripe shared payment
token for Stripe's handler (com.stripe.payments)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, TypeGuard, cast

from ..._internal._checkout import total
from ..._internal._checkouts import amount_cap, warn_sending_a_card
from . import _models as models
from ._common import ATTACHMENT

if TYPE_CHECKING:
    from collections.abc import Generator

    import httpx

    from ..._internal._options import CredentialStep
    from ..._internal._spt import TokenIssuer
    from ..._internal.picking._marks import McpSession

CARD_NUMBERS = ("card", "pan")  # what UCP's SDK calls a card's number: "pan" since 0.5.0, "card" before


def tokenize(
    http: httpx.Client | httpx.AsyncClient,
    url: str = "/tokenize",
    *,
    limit: int | None = None,
    headers: dict | None = None,
    **fields: Any,
) -> CredentialStep:
    """Return a credential step that asks your payment handler's tokenizer for a token.

    Use it as `provo.pay(..., options=provo.ucp(cart=..., credential=ucp.tokenize(...)))`. The token is bound to
    the checkout (`binding`) and
    limited to its total (`usage_limits`), or to `limit` when that is less. When `http` is attached with
    `ucp.attach()`, the token's limit becomes the receipt's `intent.maxMoney`. A card's details are sent with a
    warning in the log, since Provo can't tell from them whether the card is locked to a merchant.

    Args:
        http: The tokenizer's client, an `httpx.Client` or `httpx.AsyncClient`. The step is sync or async to match.
        url: The tokenizer's path or URL.
        limit: A lower cap than the checkout's total, in minor units.
        headers: Headers sent with the request, for example your handler's API key.
        **fields: Your fields for the tokenizer, for example `credential=`, what to tokenize, as your handler
            takes it.

    Returns:
        The step. Given the checkout, it returns what the tokenizer answers: the instrument's credential.
    """

    def request(checkout: dict) -> dict:
        if isinstance(fields.get("credential"), dict) and fields["credential"].get("type") in CARD_NUMBERS:
            warn_sending_a_card("ucp.tokenize", "the business's payment handler")
        binding = {"type": "dev.ucp.shopping.checkout", "id": checkout["id"]}
        usage = {"max_amount": amount_cap(total(checkout), limit), "currency": checkout.get("currency")}
        return {**fields, "binding": binding, "usage_limits": usage}

    if _is_async(http):

        async def astep(checkout: dict) -> dict:
            r = await http.post(url, json=request(checkout), headers=headers)
            r.raise_for_status()
            return r.json()

        return astep

    def step(checkout: dict) -> dict:
        r = cast("httpx.Client", http).post(url, json=request(checkout), headers=headers)
        r.raise_for_status()
        return r.json()

    return step


def issue_shared_payment_token(
    client: httpx.Client | httpx.AsyncClient | McpSession,
    *,
    key: str | TokenIssuer,
    payment_method: str,
    seller: str | None = None,
    limit: int | None = None,
    expires_in: int = 900,
    base_url: str | None = None,
) -> CredentialStep:
    """Return a credential step that issues a Stripe shared payment token for a checkout.

    For a checkout that takes Stripe's UCP payment handler (com.stripe.payments). The agent's Stripe account issues
    the token from `payment_method` to the business's Stripe profile, for at most the checkout's total, until
    `expires_in` seconds from now. The policies `client` was attached with decide the token's limit before it is
    issued, and the limit becomes the receipt's `intent.maxMoney`. A checkout whose payment handlers don't include
    Stripe's is refused with `NotTaken` (a ValueError) before anything is issued. The business can charge the
    token once: one charge uses it up, even below its limit.

    Args:
        client: The client or MCP session you attached (`ucp.attach()` or `ucp.attach_mcp()`) and pay the
            checkout through. The step is sync or async to match; over MCP it is async.
        key: The agent's Stripe secret or restricted key (`sk_...` or `rk_...`), or a vault that holds it.
        payment_method: A PaymentMethod on the agent's Stripe account (`pm_...`).
        seller: The business's Stripe profile (`profile_...`). By default, the one the checkout's Stripe handler
            names in its `config.business_profile`.
        limit: A lower cap than the checkout's total, in minor units.
        expires_in: The token's lifetime, in seconds.
        base_url: A Stripe API URL to use in place of Stripe's own, for example a stand-in's.

    Returns:
        The step. Given the checkout, it returns the instrument's credential:
        `{"type": "stripe_payment_token", "token": "spt_..."}`.

    Raises:
        TypeError: `client` wasn't attached, or `key`, `payment_method`, `seller`, `expires_in` or `base_url` is
            malformed.
        ImportError: Stripe's SDK (stripe) is not installed.
    """
    from ..._internal import _spt
    from ..._internal.block._deciding import adeciding, deciding
    from ..._internal.block._state import current

    a = getattr(client, ATTACHMENT, None)
    if a is None:
        raise TypeError("client: the client you attached (ucp.attach or ucp.attach_mcp), that pays the checkout")
    _spt.check(key, payment_method, expires_in, where="ucp.issue_shared_payment_token")
    _spt.check_base_url(base_url, "ucp.issue_shared_payment_token")
    _spt.check_sdk("ucp.issue_shared_payment_token")
    if seller is not None and (not isinstance(seller, str) or not seller.startswith("profile_")):
        raise TypeError("seller: the business's Stripe profile (profile_...)")

    def request(checkout: dict) -> Generator[Any, Any, tuple[dict, str | None]]:
        # steps run by deciding(): the sync step asks the policies as it goes, the async one awaits them
        _stripe_pays(checkout)  # the business's handlers first: nothing is issued to one that takes no Stripe token
        cap, currency = amount_cap(total(checkout), limit), checkout.get("currency")
        if cap is None or not currency:
            raise ValueError("the checkout has no total to limit its token to")
        profile = seller or business_profile(checkout)
        binding = {"type": "dev.ucp.shopping.checkout", "id": checkout["id"]}
        at, expires = _spt.expiry(expires_in)
        state = current()
        if state is not None and _spt.through_vault(key):  # the vault issues only to the profile the policy approved
            state.stripe_profile = profile
        if state is not None:  # decided at its limit before it's issued, and recorded, as a tokenizer's request is
            limits = {"max_amount": cap, "currency": currency, "expires_at": expires}
            yield from a.call_steps(
                state, "tokenize", None, {"binding": binding, "usage_limits": limits}, None, None, {}
            )
        fields = _spt.params(
            payment_method=payment_method,
            seller=profile,
            max_minor=cap,
            currency=currency,
            expires_at=at,
            metadata={"ucp_checkout": checkout["id"]},
        )
        return fields, (_spt.idempotency_key(state.key, fields) if state is not None else None)

    def credential(token: str) -> dict:
        return {"type": "stripe_payment_token", "token": token}

    if a.transport == "mcp" or _is_async(client):

        async def astep(checkout: dict) -> dict:
            return credential(await _spt.aissue(key, *await adeciding(request(checkout)), base_url))

        return astep

    def step(checkout: dict) -> dict:
        return credential(_spt.issue(key, *deciding(request(checkout)), base_url))

    return step


STRIPE_HANDLER = "com.stripe.payments"  # Stripe's UCP payment handler


def business_profile(checkout: dict) -> str:
    """Return the business's Stripe profile, as its checkout names it.

    The profile is the `config.business_profile` of the Stripe handler (com.stripe.payments) the checkout lists.
    With several Stripe handlers, it is the one the selected instrument pays through.

    Args:
        checkout: The checkout as the business returned it.

    Returns:
        The profile id (`profile_...`).

    Raises:
        ValueError: The checkout names no profile, or more than one.
    """
    from ..._internal._checkouts import _selected

    handlers = list(_handlers(checkout).get(STRIPE_HANDLER) or [])
    chosen = (_selected(checkout) or {}).get("handler_id")
    if chosen is not None and any(h.id == chosen for h in handlers):
        handlers = [h for h in handlers if h.id == chosen]
    profiles = {str((h.config or {}).get("business_profile") or "") for h in handlers} - {""}
    if len(profiles) != 1:
        said = "names none" if not profiles else "names several"
        raise ValueError(
            f"seller: the business's Stripe profile (profile_...): its checkout {said} "
            f"({STRIPE_HANDLER}'s config.business_profile)"
        )
    return profiles.pop()


def _stripe_pays(checkout: dict) -> None:
    """Raise `NotTaken` unless the checkout lists Stripe's handler, or lists no handlers at all.

    The business's choice comes first. `NotTaken` is raised before anything is issued, so `provo.pay()` moves to
    your next option."""
    from ..._internal.picking._offers import NotTaken

    listed = _handlers(checkout)
    if listed and STRIPE_HANDLER not in listed:
        raise NotTaken(
            f"the business's payment handlers are {', '.join(listed)}, not Stripe's ({STRIPE_HANDLER}, in its "
            "checkout's ucp.payment_handlers): a Stripe token can't pay it, so pay through one it lists with a "
            "credential step of yours (credential=)"
        )


def _handlers(checkout: dict) -> dict:
    """Return the payment handlers a checkout lists (`ucp.payment_handlers`), by name; empty when it isn't one."""
    c, _ = models.checkout(checkout)
    return dict((c.ucp.payment_handlers or {}) if c is not None else {})


def _is_async(http: object) -> TypeGuard[httpx.AsyncClient]:
    import httpx

    return isinstance(http, httpx.AsyncClient)
