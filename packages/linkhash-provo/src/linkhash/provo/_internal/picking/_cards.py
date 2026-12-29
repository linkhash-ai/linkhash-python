"""Paying by card: the cards in the order they're tried, most locked down first, each through its issuer."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from .._reply import reply_of
from ..setting_up._rails import cards_for, checkout_settings, has_rail
from ._asking import _deciding
from ._marks import _MARK, ALL_RAILS
from ._steps import _block, _done, _rail_of
from ._via import _rails

if TYPE_CHECKING:
    from ...rails.card import Cards
    from ..block._payment import Payment
    from ._marks import RailsGiven
    from ._one import OnePayment


def _pay_card(one: OnePayment, agent_name: str) -> Payment:
    """Make one card purchase in one payment block, then run your charge step.

    The card is the one named, a named card limited for the purchase, or a new card issued for it. Raises
    TypeError or ValueError, before anything is read or written, when the call is malformed."""
    url, card, card_limit, charge = one.url, one.card, one.card_limit, one.charge
    if not callable(charge):
        raise TypeError("charge: your step that hands the card to the merchant, who charges it (it's given the card)")
    if one.rail not in (None, "card"):
        raise ValueError(f"rail={one.rail!r}, but card= pays with a card")
    cards = _issuer_of(one.via, card)
    who = {
        "merchant": one.merchant or url,
        "url": url,
        "keep_open": one.keep_open,
    }  # the url: what an allowlist matches
    with _deciding(one.policy, one.mandate, one.mandate_ref), _block(one, agent_name) as p:
        p.rail = "card"
        if card_limit is None:
            # a refusal (a policy, the mandate) raises here: never handed over
            cards.paying_with(cast("str", card), **who)
            handed = card
        elif card is None:
            handed = cards.issue(card_limit, **who)
        else:
            handed = cards.use(card, card_limit, **who)
        try:
            p.response = reply_of(charge(handed))  # your step's answer: an HTTP reply, or your own value
        except Exception as e:  # the merchant's answer, or what stopped it: the card's charges are the receipt
            p.error = e
    return _done(p)


def cards_in_lock_order(via: RailsGiven, cards: tuple[str, ...]) -> list[str]:
    """Return the active cards of provo.card([...]), most locked down first: the order pay() tries them in.

    Reads each card from its issuer, and raises as `locked_first()` does."""
    from ...rails.card import locked_first

    return [card for _, card in locked_first([(_issuer_of(via, c), c) for c in cards])]


def _issuer_of(via: RailsGiven, card: str | None) -> Cards:
    """Return the attached cards client that pays with this card id.

    With setup()'s rails, the issuer whose card ids look like it. In a list of clients, the one whose issuer accepts
    the id, else the first, whose own check then says what is wrong. Raises before anything is read."""
    rails = _rails(via)
    if rails is not None:
        return cards_for(rails, card)
    if isinstance(via, dict) or not isinstance(via, (list, tuple)):
        raise TypeError("rails: what provo.setup() returned, or a list of the clients attach() returned")
    given: list[Any] = [c for c in via if _rail_of(c) == "card"]
    if not given:
        raise ValueError("rails: a card payment needs the cards attach() returned (stripe.issuing or lithic)")
    for cards in given if card is not None else ():
        try:
            cards.issuer.check_card_id(card)
        except ValueError:
            continue
        return cards
    return given[0]


def _attached(via: RailsGiven) -> list[tuple[str, object, str | None]]:
    """Return (rail, client, transport) for each client in via, in order.

    For what provo.setup() returned, one entry per rail it set up, with the rails object standing in as the
    client."""
    rails = _rails(via)
    if rails is not None:
        order = (*rails.preferred_rails, "ucp", "acp", "card")
        found = []
        for r in (r for r in order if has_rail(rails, r)):
            transports = checkout_settings(rails, "ucp").transports if r == "ucp" else (None,)
            found += [(r, rails, t) for t in transports]
        return found
    if isinstance(via, dict) or not isinstance(via, (list, tuple)) or not via:
        raise TypeError("rails: a list of the clients attach() returned, in your order of preference")
    out = []
    for client in via:
        rail, _, transport = getattr(client, _MARK, (None, None, None))
        if rail not in ALL_RAILS:
            raise TypeError(f"rails: {type(client).__name__} isn't a client Provo attached: what attach() returned")
        out.append((rail, client, transport))
    return out
