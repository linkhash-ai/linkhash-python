"""Check that each decision token is used for one payment, across every receipt given to `verify()`.

A token allows the one payment its idempotency key names. That payment's receipts may repeat it: the attempt's
receipt and what resolves it, a retry of the same attempt, or the steps of one payment channel. A second payment
(another idempotency key) with the same token's `jti` or `decisionId` is a token used twice. A receipt with no
idempotency key is a payment of its own. See section 3.8 of the receipt spec.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from linkhash.core.decision_tokens import read
from linkhash.core.parse import dict_at

SINGLE_USE = ("jti", "decisionId")  # the claims that name one use of a token


class TokensUsedOnce:
    """`verify()`'s check that no decision token is on two payments.

    Args:
        receipts: Given a chain, returns its payment receipts (leaving out records of the other types given).
    """

    def __init__(self, receipts: Callable[[Sequence[dict]], list[dict]]) -> None:
        self._receipts = receipts

    def check_chain(self, chain: Sequence[dict]) -> tuple[str, str | None] | None:
        """Return None: what this checks spans chains (see `check_chains`)."""
        return None

    def check_chains(self, chains: Sequence[Sequence[dict]]) -> tuple[str, str | None] | None:
        """Return (error, receiptId) for the first token found on two payments, or None."""
        first: dict[tuple[str, object], tuple[object, str]] = {}  # (claim, its value): the payment it was first on
        n = 0
        for chain in chains:
            for receipt in self._receipts(chain):
                n += 1
                payment = payment_of(receipt, n)
                for claims in _token_claims(receipt):
                    for claim in SINGLE_USE:
                        value = claims.get(claim)
                        if not isinstance(value, str) or not value:
                            continue
                        was, named = first.setdefault((claim, value), payment)
                        if was != payment[0]:
                            return (
                                f"a decision token used for two payments: its {claim} {value[:80]!r} is on "
                                f"{_both(named, payment[1])} (a token allows one)",
                                receipt.get("receiptId"),
                            )
        return None


def payment_of(receipt: dict, n: int) -> tuple[object, str]:
    """Return (what identifies the receipt's payment, how to name it in a message).

    That is its idempotency key. A receipt with none (malformed, or read without its schema) is a payment of its
    own, told apart by `n`, its place among those given."""
    key = receipt.get("idempotencyKey")
    if isinstance(key, str) and key:
        return key, f"idempotencyKey {key[:80]!r}"
    return ("no idempotencyKey", n), f"receipt {str(receipt.get('receiptId'))[:80]!r} (no idempotencyKey)"


def _both(first: str, second: str) -> str:
    """The two payments, named: "idempotencyKey 'a' and 'b'" when both have one."""
    keyed = "idempotencyKey "
    both_keyed = first.startswith(keyed) and second.startswith(keyed)
    return f"{first} and {second.removeprefix(keyed) if both_keyed else second}"


def _token_claims(receipt: dict) -> list[dict]:
    """The claims of each decision token the receipt's verdict carries, those that can be read."""
    found = []
    for d in dict_at(receipt, "verdict").get("decisions") or ():
        token = d.get("decisionToken") if isinstance(d, dict) else None
        if token is None:
            continue
        try:
            found.append(read(token)[1])
        except (ValueError, TypeError):
            continue
    return found
