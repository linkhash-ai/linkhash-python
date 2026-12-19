"""The card rail through Stripe Issuing: pay with cards your agent issued, and read what happened to them.

`attach()` wraps your `stripe.StripeClient`; `Cards.paying_with()` names the card that pays inside a `payment()`
block. When the block ends, Provo reads the card's authorizations and writes one receipt. Provo only reads, so a
restricted key with read access to Issuing is enough. `resolve()` records a later capture, and `money_back()` reads
refunds and disputes. stripe-python is used only through the client you pass in.

    from stripe import StripeClient
    from linkhash.provo import LocalSigner, payment
    from linkhash.provo.rails.card.stripe import attach

    cards = attach(LocalSigner(agent_seed), StripeClient(read_only_key), policy=limits)
    with payment(agent_name="trip-agent", idempotency_key="trip-flight", prev_hash=last_hash) as p:
        cards.paying_with(card_id, merchant="Example Air")
        checkout(card_number, cvc, exp_month, exp_year)  # your agent's own step
    last_hash = p.receipt.receipt_hash
"""

from .._cards import Cards, IssuedCard
from .._checks import CardChecks
from ._attach import attach, money_back, resolve
from ._conformance import pov_outcome  # for the outcome vocabulary's conformance vectors
from ._issuer import StripeIssuer

__all__ = [
    "CardChecks",
    "Cards",
    "IssuedCard",
    "StripeIssuer",
    "attach",
    "money_back",
    "pov_outcome",
    "resolve",
]
