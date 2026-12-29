"""`quote()` and `aquote()`: the price and the option to pay with, found without paying or recording anything."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from ...spec.quote import Quote
from .._options import URL_RAILS, CardOption, Http, as_http, rail_of
from .._reading import reading_at_most
from .._running import run_to_completion, warn_if_on_event_loop
from ..picking._asking import aask, ask
from ..picking._one import OneQuote
from ..picking._quote_one import _aquote_one, _quote_one
from ..picking._via import _rails
from ._parts import _answer, _chosen, _given, _judged, _mandates, _missing, _policies, _quote_kwargs, _url_clients
from ._tries import _at_most

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ...mandates.ap2 import Mandate
    from .._options import PaymentOption
    from .._policy import Policy
    from ..picking._marks import AttachedClient, RailsGiven


def quote(
    to: str | Http,
    *,
    rails: RailsGiven,
    options: PaymentOption | Sequence[PaymentOption] | None = None,
    mandates: Mandate | Sequence[Mandate] | None = None,
) -> Quote:
    """Find out what to pay a merchant, and how, without paying.

    Each option gets the rail's own quote, in your order: the merchant's offer, what your policies say, and then
    what the user's mandate says on a UCP checkout that carries one. The first option that can be paid is the
    quote, and the other options' quotes are in its `alternatives`. `pay(quote)` pays it, signing exactly the terms
    quoted. The URL rails (x402 and MPP) ask the merchant once, since its 402 reply names every rail it takes.

    "Best" means first in your order, not cheapest: Provo converts no currencies, so prices in two currencies can't
    be compared. No receipt is made and nothing is held. Called on a running event loop, it blocks the loop and
    warns with RuntimeWarning: await `aquote()` there instead.

    Args:
        to: The merchant's URL, or `provo.http(url, ...)` for another request, such as a checkout business's
            endpoint.
        rails: What `provo.setup()` returned, or a list of the clients you attached yourself. The policy each was
            set up or attached with is what the quote is checked against.
        options: What you may pay with, in your order: "x402", "mpp", `provo.ucp(...)`, `provo.acp(...)` or
            `provo.card(...)`, one or a list. By default, the URL rails these rails pay.
        mandates: The user's AP2 mandates, one or a list with one per currency. Only a UCP checkout under UCP's AP2
            extension carries them, and they decide after the rails' policy.

    Returns:
        The `Quote` for the first payable option, or for the first option if none is payable.

    Raises:
        TypeError: A mandate or policy isn't one Provo made.
    """
    warn_if_on_event_loop("quote", "provo.aquote")
    if _rails(rails) is not None:  # a setup()'s clients are async, MPP's among them: a card is only described
        return run_to_completion(_aquote_reading(to, rails, options, mandates, cards=True))
    with reading_at_most(_at_most(to)):
        return _quote(to, rails=rails, options=options, mandates=mandates)


def _quote(
    to: str | Http,
    *,
    rails: RailsGiven,
    options: PaymentOption | Sequence[PaymentOption] | None = None,
    mandates: Mandate | Sequence[Mandate] | None = None,
    policy: Policy | Sequence[Policy] | None = None,
) -> Quote:
    """Quote each option in turn; `quote()` documents the arguments."""
    via = rails  # what picking/'s one-option calls take
    req, chosen_options = as_http(to), _given(via, options)
    held, policies = _mandates(mandates), _policies(policy)
    asked, per_option = None, []
    for option in chosen_options:
        if (missing := _missing(via, option)) is not None:
            per_option.append(_judged(missing, req, option, None, policies))
            continue
        url_rail = rail_of(option) in URL_RAILS
        if url_rail and asked is None:
            asked = ask(via, req.url, req.method, req.options())
        q = _quote_one(
            OneQuote(
                url=req.url,
                via=via,
                method=req.method,
                policy=list(policies),
                mandate=list(held) or None,
                asked=asked if url_rail else None,
                **_quote_kwargs(option),
                **req.options(),
            )
        )
        per_option.append(_judged(q, req, option, list(held) or None, policies, _answer(asked) if url_rail else None))
    return _chosen(per_option)


async def aquote(
    to: str | Http,
    *,
    rails: RailsGiven,
    options: PaymentOption | Sequence[PaymentOption] | None = None,
    mandates: Mandate | Sequence[Mandate] | None = None,
) -> Quote:
    """Find out what to pay a merchant, and how, from asyncio, without paying.

    The async form of `quote()`. It uses async clients: the ones `provo.setup()` makes for the call, or async
    clients you attached yourself. It also quotes UCP checkouts over their MCP binding
    (`provo.ucp(transport="mcp", ...)`). Cards are synchronous: quote them with `quote()`.

    Args:
        to: The merchant's URL, or `provo.http(url, ...)` for another request.
        rails: What `provo.setup()` returned, or a list of async clients you attached yourself.
        options: What you may pay with, in your order, as `quote()` takes them. By default, the URL rails these
            rails pay.
        mandates: The user's AP2 mandates, one or a list with one per currency.

    Returns:
        The `Quote` for the first payable option, or for the first option if none is payable.

    Raises:
        TypeError: An option is a card, or a mandate or policy isn't one Provo made.
    """
    return await _aquote_reading(to, rails, options, mandates)


async def _aquote_reading(
    to: str | Http,
    rails: RailsGiven,
    options: PaymentOption | Sequence[PaymentOption] | None,
    mandates: Mandate | Sequence[Mandate] | None,
    *,
    cards: bool = False,
) -> Quote:
    """aquote(), reading at most what `to` says of the answer. cards: take a card too, as quote() does."""
    with reading_at_most(_at_most(to)):
        return await _aquote(to, rails=rails, options=options, mandates=mandates, cards=cards)


async def _aquote(
    to: str | Http,
    *,
    rails: RailsGiven,
    options: PaymentOption | Sequence[PaymentOption] | None = None,
    mandates: Mandate | Sequence[Mandate] | None = None,
    policy: Policy | Sequence[Policy] | None = None,
    cards: bool = False,
) -> Quote:
    """Quote each option in turn; `aquote()` documents the arguments. cards: whether a card is taken."""
    via = rails  # what picking/'s one-option calls take
    req, chosen_options = as_http(to), _given(via, options)
    held, policies = _mandates(mandates), _policies(policy)
    if not cards and any(isinstance(option, CardOption) for option in chosen_options):
        raise TypeError("a card's adapter is sync: provo.quote(..., options=provo.card(...))")
    asked, per_option = None, []
    present = [o for o in chosen_options if _missing(via, o) is None]
    async with _url_clients(via, present) as url_via:
        for option in chosen_options:
            if (missing := _missing(via, option)) is not None:
                per_option.append(_judged(missing, req, option, None, policies))
                continue
            url_rail = rail_of(option) in URL_RAILS
            if url_rail and asked is None:
                asked = await aask(cast("list[AttachedClient]", url_via), req.url, req.method, req.options())
            one = OneQuote(
                url=req.url,
                via=cast("list[AttachedClient]", url_via) if url_rail else via,
                method=req.method,
                policy=list(policies),
                mandate=list(held) or None,
                asked=asked if url_rail else None,
                **_quote_kwargs(option),
                **req.options(),
            )
            # a card's quote asks nobody anything: it says a card can't ask a price
            q = _quote_one(one) if isinstance(option, CardOption) else await _aquote_one(one)
            answer = _answer(asked) if url_rail else None
            per_option.append(_judged(q, req, option, list(held) or None, policies, answer))
    return _chosen(per_option)
