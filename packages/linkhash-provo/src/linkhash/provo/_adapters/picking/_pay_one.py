"""Paying one option in one payment block: the rail's client pays, and the block's receipt says how it ended."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .. import _reading
from .._replay import answer_of, replaying
from .._reply import http_reply
from ._asking import _aprobe, _deciding, _first, _probe, _waiting
from ._cards import _pay_card
from ._offers import NoRailOffered, offered_by
from ._steps import _block, _done, _pick, _session
from ._via import _agent, _async_via, _hint, _only, _sync_via

if TYPE_CHECKING:
    from ..block._payment import Payment
    from ._offers import _Answered
    from ._one import OnePayment


def _pay_rail(via: dict, url: str, response: _Answered | None, hint: str = "") -> str:
    """Return the rail to pay over, or raise NoRailOffered before anything is signed."""
    if response is not None and response.status_code == 402:
        offered = offered_by(response)
        rail = _pick(via, offered)
        if rail is None:
            raise NoRailOffered(url, via, offered, hint if "mpp" in offered else "")
        return rail
    return next(iter(via))  # free, or unreachable: the first client asks again, and its receipt records what happened


def _raise_a_mandate_s_refusal() -> None:
    """Re-raise the error being handled if a policy or the mandate stopped this payment.

    The block then raises PolicyBlocked, MandateViolation or ApprovalRequired, as a block of your own would."""
    from ..block._state import current

    state = current()
    if state is not None and (state.denied or state.asked):
        raise


def _pay_one(one: OnePayment) -> Payment:
    """Pay one option in one payment block and return the block.

    A card goes to the card path and a checkout (`cart=` or `checkout=`) to the checkout path. Otherwise the URL is
    paid over the first client in `via` whose rail the seller's 402 offers; a URL that doesn't ask for payment goes
    through the first client, as it would on its own. `one.policy` holds the library's own per-call policies, which
    decide before the policy the client was attached with. A mandate applies only to a UCP checkout under UCP's AP2
    extension, and never decides alone.

    Raises PolicyBlocked (MandateViolation for the mandate) or ApprovalRequired for a refusal before signing, with
    the block as `e.payment`. Raises NoRailOffered, with no receipt, when the seller offers none of the rails."""
    from .._pay_checkouts import _pay_checkout, _transport_for_checkouts  # here: they use this module's helpers

    agent_name, hint = _agent(one.via, one.agent_name), _hint(one.via, True)
    _transport_for_checkouts(one.transport, one.cart, one.checkout)
    if one.pays_by_card:
        return _pay_card(one, agent_name)
    if one.checks_out:
        return _pay_checkout(one, agent_name)
    picked, options = _only(_sync_via(one.via), one.rail), one.request_options
    with _deciding(one.policy, one.mandate, one.mandate_ref):
        asked = one.asked if one.asked is not None else _probe(_first(picked), one.url, one.method, options)
        response, _ = asked
        chosen = _pay_rail(picked, one.url, response, hint)
        # the SDK reads the answer in hand (pay(q): the quoted terms), so only the paid request is sent
        with _block(one, agent_name) as p, replaying(answer_of(response)):
            p.rail = chosen
            try:
                # x402's requests, its answer read up to the most asked for
                waited = _waiting(picked[chosen], options)
                p.response = http_reply(_reading.request(picked[chosen], one.method, one.url, **waited))
            except Exception as e:  # a lost reply or the rail's refusal: the receipt is set anyway
                _raise_a_mandate_s_refusal()
                p.error = e
    return _done(p)


async def _apay_one(one: OnePayment) -> Payment:
    """Pay one option with async clients, as `_pay_one()` does.

    Also pays checkouts over UCP's MCP binding, and each request of an MPP session, whose manager pays by voucher.
    Cards are synchronous and raise TypeError here."""
    from .._pay_checkouts import _apay_checkout, _transport_for_checkouts  # here: they use this module's helpers

    if one.pays_by_card:
        raise TypeError("a card's adapter is sync: provo.pay(..., options=provo.card(...))")
    agent_name = _agent(one.via, one.agent_name)
    _transport_for_checkouts(one.transport, one.cart, one.checkout)
    if one.checks_out:
        return await _apay_checkout(one, agent_name)
    options = one.request_options
    async with _async_via(one.via) as clients:
        picked = _only(clients, one.rail)
        with _deciding(one.policy, one.mandate, one.mandate_ref):
            asked = one.asked if one.asked is not None else await _aprobe(_first(picked), one.url, one.method, options)
            response, _ = asked
            chosen = _pay_rail(picked, one.url, response)
            with _block(one, agent_name) as p, replaying(answer_of(response)):
                p.rail = chosen
                client = picked[chosen]
                try:
                    if _session(client):  # an MPP session: its manager pays the request, by voucher
                        p.response = http_reply(await client.fetch(one.url, method=one.method, **options))
                    else:  # x402's or MPP's httpx client
                        p.response = http_reply(await _reading.arequest(client, one.method, one.url, **options))
                except Exception as e:
                    _raise_a_mandate_s_refusal()
                    p.error = e
    return _done(p)
