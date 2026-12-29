"""Check that every key the receipt spec gives a receipt's objects is present, even when null, and that each amount is
written as the spec says.

A key the spec doesn't name is allowed, and nothing that checks a receipt reads it. The verdict's shape is checked
with its decisions, in `verdicts`. See sections 3 and 3.1 of the receipt spec (specs/provo-receipt-format.md).
"""

from . import _principal as principals
from .models import Money

__all__ = [
    "AMOUNTS",
    "MONEY",
    "OBJECTS",
    "OR_NULL",
]

# The objects every receipt carries, and each one's keys.
OBJECTS = {
    "agent": ("name", "keyFingerprint", "signer"),
    "intent": ("to", "maxMoney", "purposeHash", "mandateRef", "mandate"),
    "attempt": ("attemptNo", "rail"),
    "outcome": ("status", "stage", "finalityClass"),
    "timestamps": ("createdAt", "policyAt", "railSubmittedAt", "finalAt"),
}
# The objects that may be null instead, and each one's keys when it isn't.
OR_NULL = {
    "offer": ("amount", "rail", "offerRef", "expires", "network", "payTo"),
}
MONEY = ("amount", "currency")
# Where an amount is (outer object, key; None: the top level). Each is null, or has both keys.
AMOUNTS = (("intent", "maxMoney"), ("offer", "amount"), (None, "amountSettled"), (None, "amountReported"))


def problem(r: dict) -> str | None:
    """What a receipt's objects lack, or None."""
    for name, keys in (*OBJECTS.items(), *OR_NULL.items()):
        value = r.get(name)
        if value is None and name in OR_NULL:
            continue
        if not isinstance(value, dict):
            return f"malformed receipt: {name} must be an object (PRF §3)"
        found = _missing(value, keys, name)
        if found:
            return found
    number = r["attempt"]["attemptNo"]
    if type(number) is not int or number < 1:
        return "malformed receipt: attempt.attemptNo is which try of the payment this is, from 1 (PRF §3.1)"
    try:
        principals.check(r.get("principal"))
    except ValueError as e:
        return f"malformed receipt: {e} (PRF §3.1)"
    if not isinstance(r["intent"]["to"], dict):
        return "malformed receipt: intent.to must be an object (PRF §3)"
    for outer, key in AMOUNTS:
        holder = r if outer is None else r.get(outer)
        amount = holder.get(key) if isinstance(holder, dict) else None
        if amount is None:
            continue
        where = key if outer is None else f"{outer}.{key}"
        if not isinstance(amount, dict):
            return f"malformed receipt: {where} must be an amount, or null (PRF §3)"
        found = _missing(amount, MONEY, where)
        if found:
            return found
        try:
            Money(**{k: amount[k] for k in MONEY})
        except (TypeError, ValueError) as e:
            return f"malformed receipt: {where}: {e} (PRF §3.1)"
    return None


def _missing(value: dict, keys: tuple, where: str) -> str | None:
    absent = [k for k in keys if k not in value]
    if not absent:
        return None
    named = ", ".join(f"{where}.{k}" for k in absent)
    return f"malformed receipt: no {named} (PRF §3.1: every key, null when unknown)"
