"""The card rail: pay a merchant that has no agent protocol with a card your agent holds.

Receipts say `"rail": "card"` whoever issued the card, and name the issuer in `railDetail.issuer`. This package holds
what every issuer shares: paying inside a `payment()` block, outcomes, receipts, `resolve`, refunds and disputes, and
`CardChecks`. Each issuer has its own subpackage:

- `linkhash.provo.rails.card.stripe`: Stripe Issuing.
- `linkhash.provo.rails.card.lithic`: Lithic.

To add an issuer of your own, implement `Issuer`.
"""

from ._cards import Cards, IssuedCard, locked_first, most_locked
from ._checks import CardChecks
from ._common import CardView, Charge
from ._issuer import Issuer
from ._issuers import issuer_for
from ._money_back import money_back_with
from ._resolve import resolve_with

__all__ = [
    "CardChecks",
    "CardView",
    "Cards",
    "Charge",
    "IssuedCard",
    "Issuer",
    "issuer_for",
    "locked_first",
    "money_back_with",
    "most_locked",
    "resolve_with",
]
