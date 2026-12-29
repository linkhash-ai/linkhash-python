"""The merchant and payment options that `pay()` and `quote()` take.

`provo.http()` describes a request to a seller's URL. `provo.ucp()`, `provo.acp()` and `provo.card()` describe a
payment on a rail that needs its own parameters; each fixes its rail and is checked when it is made.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from ..spec.models import Money
from ..spec.names import Rail, Transport

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable

    from ..spec.quote import Quote

URL_RAILS = (Rail.X402, Rail.MPP)  # the rails a seller's 402 names

# credential=: your step, given the checkout (and, under UCP's AP2 extension, the payment mandate); sync or async
type CredentialStep = Callable[..., dict | Awaitable[dict]]

# Seconds a requests client waits on the seller when the caller gives no timeout. requests has no default and would
# wait on a stalled seller forever. A paid request waits while the seller settles, so this is generous: a timeout
# after the payment was sent leaves it settlement_unknown. httpx clients keep their own default.
REQUESTS_TIMEOUT = 60.0


@dataclass(frozen=True, kw_only=True)
class Http:
    """A request to a seller's URL, as `provo.http()` makes it. See `http()` for the fields."""

    url: str
    method: str = "GET"
    headers: dict | None = None
    params: dict | None = None
    json: object = None
    data: object = None
    timeout: float | tuple[float | None, float | None] | None = None
    max_bytes: int | None = None  # the most of the seller's answer to read; not passed to the client

    def options(self) -> dict:
        """Return the keyword arguments to pass to a requests or httpx client: only those given."""
        given = {"headers": self.headers, "params": self.params, "json": self.json, "data": self.data}
        given["timeout"] = self.timeout
        return {k: v for k, v in given.items() if v is not None}


def http(
    url: str,
    *,
    method: str = "GET",
    headers: dict | None = None,
    params: dict | None = None,
    json: object = None,
    data: object = None,
    timeout: float | tuple[float | None, float | None] | None = None,
    max_bytes: int | None = None,
) -> Http:
    """Describe a request to a merchant's URL, for `pay()` and `quote()` when a plain GET isn't enough.

    Anything else, such as auth, cookies or TLS, belongs on the client you attach, or `setup(auth=...)`.

    Args:
        url: The merchant's URL (`https://...`), or a UCP business's MCP endpoint.
        method: The HTTP method.
        headers: Headers to send.
        params: Query parameters.
        json: A JSON body.
        data: A form or raw body.
        timeout: Seconds to wait, as your client reads it. With none, an httpx client keeps its own default
            (5 seconds unless you set one) and a requests client waits 60 seconds.
        max_bytes: The most of the seller's answer to read, on x402 and MPP. Default 64 MiB. The rest is left
            unread, and `p.response.truncated` says so.

    Returns:
        The request, to pass as `to=`.

    Raises:
        ValueError: The URL, method or `max_bytes` isn't valid.
    """
    if not isinstance(url, str) or "://" not in url:  # https://...; a UCP business's MCP endpoint may be mcp://...
        raise ValueError("url: the merchant's URL, https://… (or a business's MCP endpoint)")
    if not isinstance(method, str) or not method.isalpha():
        raise ValueError(f"method: an HTTP method (GET, POST, …), not {method!r}")
    if max_bytes is not None and (isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 0):
        raise ValueError("max_bytes: the most of the seller's answer to read, a whole number of bytes")
    return Http(
        url=url,
        method=method.upper(),
        headers=headers,
        params=params,
        json=json,
        data=data,
        timeout=timeout,
        max_bytes=max_bytes,
    )


def as_http(to: object) -> Http:
    """Return `to` as a request; a plain URL becomes a GET."""
    if isinstance(to, Http):
        return to
    if isinstance(to, str):
        return http(to)
    raise TypeError("to: the merchant's URL, or provo.http(url, ...) for another request; or a quote, to pay it")


@dataclass(frozen=True, kw_only=True)
class CheckoutOption:
    """A checkout at a UCP or ACP business, as `provo.ucp()` or `provo.acp()` makes it."""

    rail: Rail
    cart: dict | None = None
    checkout: object = None  # the id of a checkout opened already, or the quote that opened it
    credential: object = None  # your step: given the checkout, the credential (UCP) or payment_data (ACP)
    profile: str | None = None  # UCP: your platform's profile URL, sent as UCP-Agent
    transport: Transport | None = None  # UCP: rest or mcp
    merchant: str | None = None
    payee: dict | None = field(default=None, repr=False)  # as the user's AP2 mandate names them (docs/mandates.md)
    instrument: dict | None = field(default=None, repr=False)
    credential_provider: str | None = None  # UCP under AP2: whom the payment mandate is for, your step's provider

    def kwargs(self) -> dict:
        """Return the rail's own parameters, as the payment code takes them."""
        return {
            "rail": self.rail,
            "cart": self.cart,
            "checkout": self.checkout,
            "credential": self.credential,
            "profile": self.profile,
            "transport": self.transport,
            "merchant": self.merchant,
            "payee": self.payee,
            "instrument": self.instrument,
            "credential_provider": self.credential_provider,
        }


def ucp(
    *,
    cart: dict | None = None,
    checkout: str | Quote | None = None,
    credential: CredentialStep | None = None,
    profile: str | None = None,
    transport: Transport | str | None = None,
    merchant: str | None = None,
    payee: dict | None = None,
    instrument: dict | None = None,
    credential_provider: str | None = None,
) -> CheckoutOption:
    """Describe a payment through a UCP (Universal Commerce Protocol) checkout, for `pay()` and `quote()`.

    `pay()`'s `to` is the business's checkout endpoint, or over MCP its MCP endpoint. Give either `cart` to open a
    checkout or `checkout` for one already open.

    Under UCP's AP2 extension, where the business signs its checkouts and the user's mandates are given, your step is
    called as `credential(checkout, payment_mandate)`. It hands the payment mandate to your credential provider,
    which checks it before issuing the payment token. What the step returns becomes the instrument's credential.

    Args:
        cart: The checkout to open, as UCP's create takes it, with your instrument in `payment.instruments`.
        checkout: The id of a checkout already open, or the quote that opened it.
        credential: Your step, sync or async: given the checkout, it returns the instrument's credential. With
            rails from `setup()` and none given, the config's Stripe shared payment token is used.
        profile: Your platform's UCP profile URL, sent as the `UCP-Agent` header.
        transport: `"rest"` (the default) or `"mcp"` (with `apay()` and `aquote()`).
        merchant: The business's URL, when its MCP endpoint is elsewhere.
        payee: The payee as the user's AP2 mandate names it, when that differs from the checkout's merchant.
        instrument: The instrument as the user's AP2 mandate names it.
        credential_provider: Under AP2, your credential provider's id, to whom the payment mandate is addressed.

    Returns:
        The option, to pass as `options=`.

    Raises:
        TypeError: Neither `cart` nor `checkout` was given, or `credential_provider` is empty.
        ValueError: `transport` is neither `"rest"` nor `"mcp"`.
    """
    _one_of(cart, checkout)
    if transport is not None:
        transport = Transport(transport)
    if credential_provider is not None and (not isinstance(credential_provider, str) or not credential_provider):
        raise TypeError("credential_provider: your credential provider's id, whom the payment mandate is for (AP2)")
    return CheckoutOption(
        rail=Rail.UCP,
        cart=cart,
        checkout=checkout,
        credential=credential,
        profile=profile,
        transport=transport,
        merchant=merchant,
        payee=payee,
        instrument=instrument,
        credential_provider=credential_provider,
    )


def acp(
    *,
    cart: dict | None = None,
    checkout: str | Quote | None = None,
    credential: CredentialStep | None = None,
    merchant: str | None = None,
    payee: dict | None = None,
    instrument: dict | None = None,
) -> CheckoutOption:
    """Describe a payment through an ACP (Agentic Commerce Protocol) checkout, for `pay()` and `quote()`.

    `pay()`'s `to` is the merchant's checkout endpoint. Give either `cart` to open a session or `checkout` for one
    already open.

    Args:
        cart: The session to open, as ACP's create takes it.
        checkout: The id of a session already open, or the quote that opened it.
        credential: Your step, sync or async: given the checkout, it returns complete's `payment_data`. With rails
            from `setup()` and none given, the config's Stripe shared payment token is used.
        merchant: The merchant's Stripe profile, which the shared payment token is issued for.
        payee: The payee as the user's AP2 mandate names it.
        instrument: The instrument as the user's AP2 mandate names it.

    Returns:
        The option, to pass as `options=`.

    Raises:
        TypeError: Neither `cart` nor `checkout` was given.
    """
    _one_of(cart, checkout)
    return CheckoutOption(
        rail=Rail.ACP,
        cart=cart,
        checkout=checkout,
        credential=credential,
        merchant=merchant,
        payee=payee,
        instrument=instrument,
    )


def _one_of(cart: dict | None, checkout: str | Quote | None) -> None:
    if cart is None and checkout is None:  # both is fine: an open checkout, with its cart for the instrument
        raise TypeError("a checkout: cart= (one to open), or checkout= (one opened already, or its quote)")


@dataclass(frozen=True, kw_only=True)
class CardOption:
    """A card payment at a merchant, as `provo.card()` makes it."""

    card: str | tuple[str, ...] | None  # several: tried one by one, the most locked first
    charge: object
    limit: Money | None = None
    merchant: str | None = None
    keep_open: bool = False
    payee: dict | None = field(default=None, repr=False)
    instrument: dict | None = field(default=None, repr=False)
    rail: Rail = Rail.CARD

    def kwargs(self) -> dict:
        """Return the rail's own parameters, as the payment code takes them."""
        return {
            "card": self.card,
            "card_limit": self.limit,
            "charge": self.charge,
            "merchant": self.merchant,
            "keep_open": self.keep_open,
            "payee": self.payee,
            "instrument": self.instrument,
        }


def card(
    card: str | list[str] | tuple[str, ...] | None = None,
    *,
    charge: Callable[[Any], object],
    limit: Money | None = None,
    merchant: str | None = None,
    keep_open: bool = False,
    payee: dict | None = None,
    instrument: dict | None = None,
) -> CardOption:
    """Describe a card payment, for `pay()` and `quote()`.

    `pay()`'s `to` is the merchant's URL, which a policy's `merchant_allowlist` matches. Given several cards, Provo
    reads each and tries the active ones, the most locked first: locked to a merchant, then single use, then the
    lowest spending limit, then the soonest expiry, then narrowed to merchant categories or countries. Your order
    breaks ties. A card that is declined or refused with no money moved gets its receipt and a log line, and the next
    card is tried.

    A card can't ask a price, so a card's quote says so and is payable, with `limit` as its ceiling. A card that
    isn't locked to a merchant is handed over with a warning in the log (docs/rails/cards.md shows how to lock one).

    Args:
        card: The card that pays (its id at your issuer), or a list of the cards that may.
        charge: Your step that hands the card to the merchant, who charges it. Its return value is `p.response`.
        limit: A `Money`. The card is limited to this purchase first; with no `card`, a card is issued for it and
            `charge` is given the issued card, number and CVC included.
        merchant: Who you pay, for the receipt. Defaults to the URL.
        keep_open: True when the merchant charges later, as with a hotel's hold.
        payee: The payee as the user's AP2 mandate names it.
        instrument: The instrument as the user's AP2 mandate names it.

    Returns:
        The option, to pass as `options=`.

    Raises:
        TypeError: `charge` isn't callable, neither `card` nor `limit` was given, or a value has the wrong type.
    """
    if not callable(charge):
        raise TypeError("charge: your step that hands the card to the merchant, who charges it (it's given the card)")
    if isinstance(card, (list, tuple)):
        if not card or not all(isinstance(c, str) and c for c in card):
            raise TypeError("card: the card that pays (its id at your issuer), or a list of the cards that may")
        card = tuple(dict.fromkeys(card)) if len(set(card)) > 1 else card[0]
    if card is None and limit is None:
        raise TypeError("card: the card that pays, or limit= to issue one for this purchase")
    if limit is not None and not isinstance(limit, Money):
        raise TypeError('limit: a Money, e.g. provo.Money("120.00", "USD")')
    return CardOption(
        card=card,
        charge=charge,
        limit=limit,
        merchant=merchant,
        keep_open=keep_open,
        payee=payee,
        instrument=instrument,
    )


def as_options(options: object, default: Iterable[object]) -> tuple:
    """Return `options` checked, as a tuple: one or a list of `"x402"`, `"mpp"` or option objects (None: default)."""
    given = default if options is None else options if isinstance(options, (list, tuple)) else [options]
    out = []
    for o in given:
        if isinstance(o, (CheckoutOption, CardOption)):
            out.append(o)
        elif isinstance(o, str) and o in URL_RAILS:
            out.append(Rail(o))
        else:
            raise TypeError(
                f'options: "x402", "mpp", or what provo.ucp(), provo.acp() or provo.card() return, not {o!r}'
            )
    if not out:
        raise TypeError("options: name what you may pay with (x402, mpp, provo.ucp/acp/card): none is set up here")
    return tuple(out)


# One of options=, as pay() and quote() take them
type PaymentOption = Rail | Literal["x402", "mpp"] | CheckoutOption | CardOption


def rail_of(option: Rail | CheckoutOption | CardOption) -> Rail:
    return option if isinstance(option, Rail) else option.rail
