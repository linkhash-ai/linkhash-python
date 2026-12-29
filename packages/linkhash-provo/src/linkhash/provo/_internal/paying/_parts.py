"""The parts of a quote() or pay() call: the options, policies and mandates given, the clients that reach the
merchant, and the plan a quote carries to pay(q)."""

from __future__ import annotations

import dataclasses
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from linkhash.core.errors import LinkHashError

from ...spec.names import Rail
from ...spec.outcome import ErrorCode
from ...spec.quote import Quote
from .._checkouts import checkout_client
from .._options import URL_RAILS, CardOption, CheckoutOption, Http, as_options, rail_of
from .._replay import answer_of
from ..picking._cards import _attached
from ..picking._pay_one import CARDS_ARE_SYNC
from ..picking._steps import _rail_of
from ..picking._via import _async_via, _check_via, _rails
from ..setting_up._rails import has_rail

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Sequence

    from ...mandates.ap2 import Mandate
    from .._options import PaymentOption
    from .._policy import Policy
    from .._replay import Answer
    from ..picking._marks import AttachedClient, RailsGiven


class QuoteNotPayable(LinkHashError, ValueError):
    """Raised by pay(quote) for a quote that can't be paid.

    The merchant takes none of your options, your policy or the user's mandate refused it, or it expired. Nothing
    is sent and no receipt is made. The quote's `alternatives` say why for each option.
    """


@dataclass(frozen=True)
class Plan:
    """What pay() pays for a quote.

    The request, the option, the mandates and policies it was decided under, and for the URL rails the merchant's
    answer whose terms pay(q) signs."""

    http: Http
    option: Rail | CheckoutOption | CardOption
    mandate: list[Mandate] | None
    policies: tuple
    payable: bool
    answer: Answer | None = None


def _default_options(via: RailsGiven) -> tuple:
    """The URL rails these clients pay (x402, MPP), in setup's preferred_rails order, used when no options are given."""
    rails = _rails(via)
    if rails is not None:
        return tuple(r for r in rails.preferred_rails if has_rail(rails, r))
    out = []
    for rail, _, _ in _attached(via):  # each one a client Provo attached, else TypeError
        if rail in URL_RAILS and rail not in out:
            out.append(rail)
    return tuple(out)


def _given(via: RailsGiven, options: PaymentOption | Sequence[PaymentOption] | None) -> tuple:
    """The options to go through: yours, checked; none given, the URL rails these clients pay."""
    return as_options(options, ()) if options is not None else as_options(None, _default_options(via))


def _mandates(mandates: Mandate | Sequence[Mandate] | None) -> tuple:
    if mandates is None:
        return ()
    given = mandates if isinstance(mandates, (list, tuple)) else [mandates]
    if given:
        from ...mandates.ap2 import Mandate  # its module imports AP2's SDK only when a mandate is made

        if not all(isinstance(m, Mandate) for m in given):
            raise TypeError("mandates: what linkhash.provo.mandates.ap2.mandate() returned, one or a list")
    return tuple(given)


def _policies(policy: Policy | Sequence[Policy] | None) -> tuple:
    from .._policy import Policy

    given = () if policy is None else (policy,) if isinstance(policy, Policy) else tuple(policy)
    if not all(isinstance(p, Policy) for p in given):
        raise TypeError("policy: what provo.policy() returned, or a list of them, in the order they decide")
    return given


def _option_kwargs(option: Rail | CheckoutOption | CardOption) -> dict:
    """The option's own parameters, as picking/'s one-option calls take them."""
    if isinstance(option, (CheckoutOption, CardOption)):
        return option.kwargs()
    return {"rail": option}


def _quote_kwargs(option: Rail | CheckoutOption | CardOption) -> dict:
    """As _option_kwargs, for quoting.

    A quote never pays, so it takes no credential step. A card is asked as its rail, whose quote says it can't ask
    a price."""
    if isinstance(option, CardOption):
        return {"rail": option.rail}
    kw = _option_kwargs(option)
    kw.pop("credential", None)
    kw.pop("credential_provider", None)  # only the payment it pays needs it: a quote's mandate is never sent
    return kw


def _has(via: RailsGiven, rail: str) -> bool:
    rails = _rails(via)
    if rails is not None:
        return has_rail(rails, rail)
    return any(_rail_of(c) == rail for c in (via if isinstance(via, (list, tuple)) else [via]))


def _missing(via: RailsGiven, option: Rail | CheckoutOption | CardOption) -> Quote | None:
    """A rail_not_configured quote for an option these clients can't pay with, or None; quote() then moves on."""
    rail = rail_of(option)
    if _has(via, rail):
        return None
    return Quote.unsupported(rail, ErrorCode.RAIL_NOT_CONFIGURED, f"no {rail} client here: set it up to pay with it")


def _set_up(via: RailsGiven, options: Sequence[Rail | CheckoutOption | CardOption], *, sync: bool) -> None:
    """Raise, before anything is sent, for an option these clients can't pay with here, whatever its place.

    ValueError when its rail isn't set up, and TypeError when its client is of the other kind (a card's is sync, and a
    client you attached is what you attached). Each is a mistake in the call, not an answer from the merchant."""
    for option in options:
        rail = rail_of(option)
        if _has(via, rail):
            continue
        if rail == Rail.CARD:
            raise ValueError("rails: a card payment needs the cards attach() returned (stripe.issuing or lithic)")
        if rail in (Rail.UCP, Rail.ACP):
            raise ValueError(f"rails: a checkout needs a {rail} client (ucp.attach, ucp.attach_mcp, acp.attach)")
        raise ValueError(f"options: {rail}: no {rail} client here: set it up to pay with it")
    if not sync and any(isinstance(option, CardOption) for option in options):
        raise TypeError(CARDS_ARE_SYNC)
    if _rails(via) is not None:  # setup() makes the clients each call needs
        return
    if any(rail_of(option) in URL_RAILS for option in options):
        _check_via(via, sync=sync)
    for option in options:
        if isinstance(option, CheckoutOption):
            checkout_client(list(cast("Sequence[AttachedClient]", via)), option.rail, sync=sync)


def _judged(
    q: Quote,
    req: Http,
    option: Rail | CheckoutOption | CardOption,
    mandate: list[Mandate] | None,
    policies: tuple,
    answer: Answer | None = None,
) -> Quote:
    """q, with what pay() needs to pay it, and whether it can be."""
    payable = isinstance(option, CardOption) or q.allowed
    return dataclasses.replace(q, plan=Plan(req, option, mandate, policies, payable, answer))


def _chosen(per_option: list[Quote]) -> Quote:
    """The best: the first option whose quote is payable, in your order; else the first. The rest are its
    alternatives."""
    best = next((q for q in per_option if q.payable), per_option[0])
    return dataclasses.replace(best, alternatives=tuple(q for q in per_option if q is not best))


@asynccontextmanager
async def _url_clients(
    via: RailsGiven, options: Sequence[Rail | CheckoutOption | CardOption]
) -> AsyncIterator[list[AttachedClient] | None]:
    """Yield the async clients for the URL rails (x402, MPP), made once for the call, or None if no option needs them.

    Setup's clients are made for each call, in its event loop. The ask, each rail's check and each payment go
    through them."""
    if not any(rail_of(o) in URL_RAILS for o in options):
        yield None
        return
    async with _async_via(via) as clients:
        yield list(clients.values())


def _answer(asked: tuple | None) -> Answer | None:
    """The merchant's answer an asked (response, error) holds, to replay and to keep on a quote's plan."""
    return answer_of(asked[0]) if asked is not None else None
