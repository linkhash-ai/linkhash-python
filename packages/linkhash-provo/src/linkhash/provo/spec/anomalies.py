"""Settlement anomalies: a settled amount that doesn't match what was agreed.

A payment that settles for more than was agreed stays `settled`, because money moved. Provo lists the problem in
the receipt's top-level `anomalies`, computed from the receipt's own amounts before signing, so `verify()` can
compute it again and an adapter can neither hide nor fake it:

    settled_in_other_currency   amountSettled's currency isn't the offer's or the ceiling's
    settled_above_offer         amountSettled > offer.amount
    settled_above_ceiling       amountSettled > intent.maxMoney (the most the payer authorized)
    settled_amount_mismatch     the rail reported (amountReported) a different amount than moved (amountSettled)

Settling below the offer is normal (x402's `upto` scheme, for example) and isn't flagged. A receipt that didn't
settle has `anomalies: null`. See section 3.4 of the receipt spec (specs/provo-receipt-format.md).
"""

from decimal import Decimal, InvalidOperation

from linkhash.core.parse import dict_at

__all__ = [
    "check_anomalies",
    "compute_anomalies",
]


def _money(d: object) -> tuple[Decimal, str] | None:
    if not isinstance(d, dict):
        return None
    amount, currency = d.get("amount"), d.get("currency")
    if not isinstance(amount, str) or not isinstance(currency, str):
        raise ValueError("amount must be a decimal string with a currency")
    try:
        value = Decimal(amount)
    except InvalidOperation:
        raise ValueError(f"amount {amount!r} isn't a decimal") from None
    if not value.is_finite():
        raise ValueError(f"amount {amount!r} isn't finite")
    return value, currency


def compute_anomalies(receipt: dict) -> list[str] | None:
    """Return the anomalies a receipt's own amounts show, or None.

    Args:
        receipt: The receipt, as a dict.

    Raises:
        ValueError: An amount is malformed.
    """
    if dict_at(receipt, "outcome").get("status") != "settled":
        return None
    settled = _money(receipt.get("amountSettled"))
    if settled is None:
        return None
    found = set()
    offer = dict_at(receipt, "offer")
    intent = dict_at(receipt, "intent")
    ceiling = intent.get("maxMoney")
    for kind, ref in (("settled_above_offer", offer.get("amount")), ("settled_above_ceiling", ceiling)):
        ref = _money(ref)
        if ref is None:
            continue
        if ref[1] != settled[1]:
            found.add("settled_in_other_currency")
        elif settled[0] > ref[0]:
            found.add(kind)
    reported = _money(receipt.get("amountReported"))
    if reported is not None and reported != settled:
        found.add("settled_amount_mismatch")
    return sorted(found) or None


def check_anomalies(receipt: dict) -> str | None:
    """Return what is wrong with a receipt's `anomalies`, or None.

    The stored list must equal the one computed from the amounts. A missing key counts as null, so leaving it out
    can't hide an anomaly.

    Args:
        receipt: The receipt, as a dict.
    """
    try:
        expected = compute_anomalies(receipt)
    except ValueError as e:
        return f"anomalies can't be computed ({e})"
    if receipt.get("anomalies") != expected:
        if "anomalies" not in receipt:
            return f"anomalies is missing, and the amounts show {expected}"
        return f"anomalies don't match the amounts (recorded {receipt.get('anomalies')}, expected {expected})"
    return None
