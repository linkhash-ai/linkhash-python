"""A rail's own cap per payment (`max_amount_per_payment`) on the checkout and card rails.

Like the x402 SDK's and pympp's caps on their rails, it is the most one payment may cost. It is set per currency,
with an optional `"default"` for currencies it doesn't name; using the default is logged each time, since an amount
without a currency means very different sums. With no default, other currencies are refused, as Provo converts
nothing. Each rail checks it before any credential is requested, and a refusal is `policy_blocked`.

`attach()` caps nothing unless given a cap. `setup()` gives each checkout and card rail the default below unless the
config sets its own, or `false` for none.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal

from ..spec.policy import amounts, plain

log = logging.getLogger("linkhash.provo")

FIELD = "max_amount_per_payment"
# The config's default cap per payment on the checkout and card rails, in any currency. Getting started and the config
# schema's rail_cap state it too; keep the three in step.
DEFAULT = Decimal("100")


@dataclass(frozen=True)
class Cap:
    """A rail's cap per payment: one per currency, and a default for any other (None: other currencies refused)."""

    per_currency: dict = field(default_factory=dict)  # {currency: Decimal}
    default: Decimal | None = None


def caps(value: object, where: str = FIELD) -> Cap | None:
    """Read and check `max_amount_per_payment`; None means no cap.

    Takes `{currency: amount}`, optionally with `"default": amount`. Raises ValueError as a policy's limits do.
    """
    if value is None or isinstance(value, Cap):
        return value
    if not isinstance(value, Mapping) or not value:
        raise ValueError(f'{where} is {{currency: amount}}, e.g. {{"USD": "100.00"}}, maybe with "default": amount')
    given = dict(value)
    default = given.pop("default", None)
    per = amounts(where, given) if given else {}
    return Cap(per, amounts(where, {"default": default})["default"] if default is not None else None)


def over(cap: Cap | None, money: dict | None, rail: str) -> str | None:
    """Return why the rail's cap refuses a payment of at most `money`, or None when it allows it.

    With a cap but no amount (a card with no limit, a checkout with no total), it refuses, since the cap can't hold.
    """
    if cap is None:
        return None
    if money is None:
        return f"the most it can cost is unknown, so {rail}'s {FIELD} can't be checked"
    currency, amount = money["currency"], Decimal(money["amount"])
    limit = cap.per_currency.get(currency)
    if limit is None:
        if cap.default is None:
            named = ", ".join(sorted(cap.per_currency))
            return f"{rail}'s {FIELD} names no cap in {currency} ({named}): Provo converts nothing"
        limit = cap.default
        said = "%s: %s names no cap in %s: its default applies, %s %s"
        log.warning(said, rail, FIELD, currency, plain(limit), currency)
    if amount > limit:
        return f"over {rail}'s {FIELD}: {plain(amount)} {currency}, more than its {plain(limit)}"
    return None
