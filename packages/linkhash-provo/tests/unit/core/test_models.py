"""Money: a decimal string and a currency, never a float, never negative. (That every amount Provo computes from
minor or atomic units is exact, whatever decimal precision the host set, is tested on the rails that pay them.)"""

import pytest

from linkhash.provo import Money


@pytest.mark.parametrize("amount", ["0.01", "0", "1000", "123456789012345678901234567890.5"])
def test_money_takes_a_decimal_string(amount):
    m = Money(amount, "USD")
    assert m.to_dict() == {"amount": amount, "currency": "USD"} and Money.from_dict(m.to_dict()) == m


@pytest.mark.parametrize("amount", [0.5, b"1"])
def test_money_s_amount_must_be_a_string(amount):
    with pytest.raises(TypeError):
        Money(amount, "USD")


@pytest.mark.parametrize("amount", ["1,5", "NaN", "-0.01"])  # not a number, not finite, below zero
def test_money_refuses_what_isn_t_an_amount(amount):
    with pytest.raises(ValueError):
        Money(amount, "USD")


@pytest.mark.parametrize(
    "amount",
    ["1e3", "1E-2", "1_000", " 1", "1 ", "+1", "-0", ".5", "1.", "١", "Infinity", ""],
    ids=[
        "exponent",
        "small-exponent",
        "underscore",
        "leading-space",
        "trailing-space",
        "plus",
        "minus-zero",
        "no-whole-part",
        "no-fraction-digits",
        "arabic-digit",
        "infinity",
        "empty",
    ],
)
def test_money_takes_an_amount_only_as_a_receipt_writes_it(amount):
    """Decimal() reads each of these, and a receipt would carry it as given, so two receipts of one amount could
    differ and a reader of the receipt's text could misread it. Catches a string taken because Decimal() reads it."""
    with pytest.raises(ValueError, match="must not be negative|invalid money amount"):
        Money(amount, "USD")


@pytest.mark.parametrize("currency", ["", 840])
def test_money_needs_a_currency(currency):
    with pytest.raises(ValueError):
        Money("1", currency)


def test_money_equality_is_by_amount_string_and_currency():
    assert Money("1", "USD") == Money("1", "USD") and Money("1", "USD") != Money("1.00", "USD")
    assert Money("1", "USD") != Money("1", "EUR") and Money.from_dict(None) is None


def test_money_takes_a_decimal_written_out_in_full():
    """Catches a Decimal refused, or written with an exponent a receipt's amount never has."""
    from decimal import Decimal

    assert Money(Decimal("1.50"), "USD") == Money("1.50", "USD")
    assert Money(Decimal("1E+2"), "USD").amount == "100"
    assert Money(Decimal("-0.00"), "USD").amount == "0.00"  # zero, whatever its sign
    with pytest.raises(ValueError, match="finite"):
        Money(Decimal("Infinity"), "USD")


def test_money_is_immutable_and_hashable():
    """Catches an amount changed after a policy or a receipt read it, and Money that can't key a dict or a set."""
    m = Money("1.50", "USD")
    with pytest.raises(AttributeError, match="immutable"):
        m.amount = "100"  # pyright: ignore[reportAttributeAccessIssue]
    assert {m: 1}[Money("1.50", "USD")] == 1 and len({m, Money("1.50", "USD"), Money("1.5", "USD")}) == 2
