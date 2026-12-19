"""The card rail through Lithic: pay with cards your agent issued, and read what happened to them.

`attach()` wraps your `lithic.Lithic` client; `Cards.paying_with()` names the card that pays inside a `payment()`
block. `resolve()` settles a pending payment later, and `money_back()` reads refunds and disputes. lithic-python is
used only through the client you pass in.

    import lithic
    from linkhash.provo import LocalSigner, payment
    from linkhash.provo.rails.card.lithic import attach

    cards = attach(LocalSigner(agent_seed), lithic.Lithic(api_key=key, environment="sandbox"), policy=limits)
    with payment(agent_name="trip-agent", idempotency_key="trip-flight", prev_hash=last_hash) as p:
        cards.paying_with(card_token, merchant="Example Air")
        checkout(pan, cvv, exp_month, exp_year)  # your agent's own step
    last_hash = p.receipt.receipt_hash
"""

from .._cards import Cards, IssuedCard
from .._checks import CardChecks
from ._attach import attach, money_back, resolve
from ._issuer import LithicIssuer

__all__ = [
    "CardChecks",
    "Cards",
    "IssuedCard",
    "LithicIssuer",
    "attach",
    "money_back",
    "resolve",
]
