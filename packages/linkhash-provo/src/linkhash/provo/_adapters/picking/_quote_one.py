"""One option's quote: the rail's terms from the merchant's answer, under your policies."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ...spec.outcome import ErrorCode
from ...spec.quote import Quote
from .._quote import by_status
from .._replay import answer_of, replaying
from ..setting_up._rails import has_rail
from ._asking import _aprobe, _deciding, _first, _probe, _rail_quote, _waiting
from ._marks import RAILS
from ._offers import NoRailOffered, offered_by
from ._steps import _pick, _rail_of, _session
from ._via import _async_via, _hint, _only, _rails, _sync_via

if TYPE_CHECKING:
    from ._offers import _Answered
    from ._one import OneQuote


def _quote_rail(
    via: dict, url: str, response: _Answered | None, error: Exception | None, hint: str = ""
) -> str | Quote:
    """The rail to ask for the quote, or the quote itself when no rail needs asking."""
    rails = "/".join(via)
    if error is not None or response is None:
        why = f"the seller didn't answer ({type(error).__name__})"
        return Quote.unavailable(rails, ErrorCode.RAIL_UNAVAILABLE, why)
    if response.status_code != 402:
        return by_status(rails, response.status_code)  # free, or unavailable: a 4xx or 5xx
    offered = offered_by(response)
    rail = _pick(via, offered)
    if rail is None:
        why = str(NoRailOffered(url, via, offered, hint if "mpp" in offered else ""))
        return Quote.unsupported(rails, ErrorCode.UNSUPPORTED_CAPABILITY, why)
    return rail


def _quote_one(one: OneQuote) -> Quote:
    """Quote one option without paying, making no receipt and holding nothing.

    A checkout's quote is the checkout itself, opened from `cart=` or read again from `checkout=`. A card can't ask
    a price, so its quote says so. Otherwise it is the quote of the first client's rail that the seller's 402
    offers: its offer, and the verdicts of the rail's own controls, each policy, and on a UCP checkout the mandate.
    A seller offering none of the rails gives an unsupported quote naming what it does offer; a reply that isn't a
    402 is free, and no reply is unavailable."""
    from .._pay_checkouts import _quote_checkout, _transport_for_checkouts  # here: they use this module's helpers

    _transport_for_checkouts(one.transport, one.cart, one.checkout)
    if one.checks_out:
        return _quote_checkout(one)  # REST: the checkout's URL names the business
    via, rail = one.via, one.rail
    rails = _rails(via)
    if rails is not None:
        cards = next(iter(rails.cards.values()), None)
        no_402 = not has_rail(rails, "x402") and not has_rail(rails, "mpp")
    else:
        given: list[Any] = list(via) if isinstance(via, (list, tuple)) else []
        cards = next((c for c in given if _rail_of(c) == "card"), None)
        no_402 = not any(_rail_of(c) in RAILS for c in given)
    if cards is not None and (rail == "card" or (rail is None and no_402)):
        return cards.quote()  # a card can't ask a price: its quote says so
    hint, picked, options = _hint(via, True), _only(_sync_via(via), rail), one.request_options
    with _deciding(one.policy, one.mandate):
        asked = one.asked if one.asked is not None else _probe(_first(picked), one.url, one.method, options)
        response, error = asked
        chosen = _quote_rail(picked, one.url, response, error, hint)
        if isinstance(chosen, Quote):
            return chosen
        with replaying(answer_of(response)):  # the rail reads the answer in hand: nothing is asked again
            waited = _waiting(picked[chosen], options)
            return _rail_quote(chosen, True)(
                picked[chosen], one.url, method=one.method, payee=one.payee, instrument=one.instrument, **waited
            )


async def _aquote_one(one: OneQuote) -> Quote:
    """Quote one option with async clients, as `_quote_one()` does."""
    from .._pay_checkouts import _aquote_checkout, _transport_for_checkouts  # here: they use this module's helpers

    _transport_for_checkouts(one.transport, one.cart, one.checkout)
    if one.checks_out:
        return await _aquote_checkout(one)
    options = one.request_options
    async with _async_via(one.via) as clients:
        picked = _only(clients, one.rail)
        if any(_session(c) for c in picked.values()):
            raise TypeError("rails: an MPP session pays by voucher: quote its price with an MPP client (mpp.attach)")
        with _deciding(one.policy, one.mandate):
            asked = one.asked if one.asked is not None else await _aprobe(_first(picked), one.url, one.method, options)
            response, error = asked
            chosen = _quote_rail(picked, one.url, response, error)
            if isinstance(chosen, Quote):
                return chosen
            with replaying(answer_of(response)):  # the rail reads the answer in hand: nothing is asked again
                return await _rail_quote(chosen, False)(
                    picked[chosen], one.url, method=one.method, payee=one.payee, instrument=one.instrument, **options
                )
