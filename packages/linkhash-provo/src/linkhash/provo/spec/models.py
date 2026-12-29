"""Money: a decimal amount and its currency, never a float."""

import re
from decimal import Context, Decimal

__all__ = [
    "EXACT",
    "UNREADABLE_PRICE",
    "Money",
    "holdable",
]

# Every amount Provo computes (minor units to decimals, sums, rates) runs under localcontext(EXACT), so it is exact
# whatever decimal precision the host application set.
EXACT = Context(prec=100, Emax=999_999, Emin=-999_999)
_WRITTEN_OUT = re.compile(r"[0-9]+(\.[0-9]+)?")  # how a receipt writes an amount: "1", "1.50"


class Money:
    """An amount of money: a decimal and its currency, never a float. Immutable and hashable.

    Two amounts are equal when they are written the same way and in the same currency: `Money("1.50", "USD")` isn't
    `Money("1.5", "USD")`, as a receipt's hash isn't.

    Args:
        amount: A non-negative decimal, as a string of digits with an optional point and digits after it ("1.50"),
            or a `Decimal`, which is written out in full.
        currency: The currency or token, for example "USD" or "USDC".

    Raises:
        TypeError: `amount` isn't a string or a `Decimal`.
        ValueError: `amount` isn't a finite, non-negative decimal, or `currency` is empty.
    """

    __slots__ = ("amount", "currency")
    amount: str
    currency: str

    def __init__(self, amount: str | Decimal, currency: str) -> None:
        if isinstance(amount, Decimal):
            if not amount.is_finite():
                raise ValueError("money amount must be finite")
            if amount < 0:
                raise ValueError("money amount must not be negative")
            amount = format(abs(amount) if amount.is_zero() else amount, "f")  # -0 is 0
        if not isinstance(amount, str):
            raise TypeError("Money amount must be a decimal string, or a Decimal")
        if not _WRITTEN_OUT.fullmatch(amount):
            negative = amount.startswith("-") and _WRITTEN_OUT.fullmatch(amount[1:])
            raise ValueError(
                "money amount must not be negative"
                if negative
                else f"invalid money amount: {amount!r}: digits, and a point with digits after it if any (no sign, "
                "exponent, spaces or underscores)"
            )
        if not isinstance(currency, str) or not currency:
            raise ValueError("currency must be a non-empty string")
        object.__setattr__(self, "amount", amount)
        object.__setattr__(self, "currency", currency)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError(f"Money is immutable: make another (can't set {name})")

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"Money is immutable (can't delete {name})")

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Money) and other.amount == self.amount and other.currency == self.currency

    def __hash__(self) -> int:
        return hash((self.amount, self.currency))

    def __repr__(self) -> str:
        return f"Money({self.amount!r}, {self.currency!r})"

    def to_dict(self) -> dict:
        """Return the amount as a receipt holds it: `{"amount": ..., "currency": ...}`."""
        return {"amount": self.amount, "currency": self.currency}

    @classmethod
    def from_dict(cls, d: dict | None) -> "Money | None":
        """Read an amount from a receipt's `{"amount", "currency"}`.

        Args:
            d: The amount as a dict, or None.

        Returns:
            The `Money`, or None when `d` is None.
        """
        if d is None:
            return None
        return cls(amount=d["amount"], currency=d["currency"])


UNREADABLE_PRICE = "the price can't be read: it isn't an amount of zero or more, in a currency"


def holdable(amount: dict | None) -> dict | None:
    """Return the amount as given, or None when a receipt can't hold it: below zero, say, or in no currency.

    A price is the seller's own word. A receipt that held one like that wouldn't verify, and neither would its chain.

    Args:
        amount: The amount as a receipt's Money dict, or None.
    """
    try:
        return amount if amount is None or Money(**amount) else None
    except (TypeError, ValueError):
        return None
