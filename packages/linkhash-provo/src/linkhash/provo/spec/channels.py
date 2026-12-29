"""Payment channels (an MPP session, an x402 batch-settlement channel) as their receipts show them.

Each deposit into escrow has an `escrowed` receipt. Paid requests that spend from it are `pending`, settlements that
pay the seller from it are `settled`, and what comes back is `released`. All of them name the channel in
`railDetail.channelId`, so a total counts each deposit once, subtracts the release, and doesn't count spending from
a deposit twice. Used by tools that add money up, such as `provo ledger` and a policy's budget.
"""

from collections.abc import Callable
from contextlib import suppress
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any

from linkhash.core.parse import dict_at

from .models import EXACT

__all__ = [
    "CHANNEL",
    "UNPAID",
    "check_chains",
]

CHANNEL = "channelId"  # railDetail key: the payment channel a receipt belongs to


def is_deposit(receipt: dict) -> bool:
    """Return whether a receipt is a deposit's own (the opening one or a top-up), whatever its outcome.

    That includes a deposit step not yet resolved (its reply lost, for example), which carries no voucher."""
    detail = dict_at(receipt, "railDetail")
    if dict_at(receipt, "outcome").get("status") == "escrowed":
        return True
    return (
        (detail.get("sessionAction") in ("open", "topUp") or detail.get("channelAction") == "deposit")
        and detail.get("cumulativeAmount") is None
        and "resolvesVia" not in detail
    )


def inside_deposit(receipt: dict) -> bool:
    """Return whether a receipt spends from a channel's deposit, so its money was counted when the deposit moved.

    A deposit's own receipt never is: a deposit whose reply was lost counts at the most it moves until the chain
    says what it did."""
    status = dict_at(receipt, "outcome").get("status")
    if status in ("escrowed", "released") or not dict_at(receipt, "railDetail").get(CHANNEL):
        return False
    return not is_deposit(receipt)


UNPAID = (
    "failed",
    "policy_blocked",
    "cancelled",
)  # vouchers the seller didn't keep; the next one may repeat the amount


def check_chains(
    chains: list[list[dict]], *, label: str, mine: Callable[[dict], bool]
) -> tuple[str, str | None] | None:
    """Check one rail's payment channels across every chain at once.

    Many instances of an agent share its key, each with its own chain, so a channel may span chains. Per channel:
    what was settled and released is at most what was escrowed, settlements' running totals only rise, each request's
    is above the last one shown accepted, and each deposit and on-chain movement is recorded once.

    Args:
        chains: Every chain, each in chain order.
        label: The start of each error message.
        mine: Given a receipt's `railDetail`, whether it is one of this rail's channel receipts.

    Returns:
        (what is wrong, the receiptId that shows it), or None.
    """
    books: dict[str, dict] = {}  # channel -> what went in, what went out, and the last receipt
    moved: dict[tuple, str | None] = {}  # (transaction, log entry or deposit, status) -> receiptId
    for chain in chains:
        rising: dict[tuple, int] = {}  # (channel, what rises) -> its last value, in this chain's order
        for r in chain:
            d = dict_at(r, "railDetail")
            if not mine(d):
                continue
            cid, status, rid = str(d[CHANNEL]).lower(), dict_at(r, "outcome").get("status"), r.get("receiptId")
            book = books.setdefault(cid, {"in": Decimal(0), "out": Decimal(0), "currency": None, "last": rid})
            if status in ("escrowed", "settled", "released"):
                wrong = _entered(book, "in" if status == "escrowed" else "out", dict_at(r, "amountSettled"))
                if wrong:
                    return f"{label}: channel {cid}{wrong}", rid
                book["last"] = rid
                where = "deposit" if status == "escrowed" else d.get("logIndex")
                if not (
                    where is None or where == "deposit" or (isinstance(where, int) and not isinstance(where, bool))
                ):
                    return f"{label}: railDetail.logIndex must be a whole number", rid  # a deposit: once, however found
                mark = (str(r.get("railReference") or "").lower(), where, status)
                if mark in moved:
                    return f"{label}: channel {cid}: one on-chain movement recorded twice ({moved[mark]}, {rid})", rid
                moved[mark] = rid
            if status == "settled" and d.get("settledTotal") is not None:
                found = _rises(rising, (cid, "settled"), d["settledTotal"], "settlements' running totals")
                if found:
                    return f"{label}: channel {cid}: {found}", rid
            elif d.get("cumulativeAmount") is not None and "resolvesVia" not in d and status not in UNPAID:
                what = "requests' running totals"
                found = _requested(
                    rising, (cid, "requests"), d, what, free=_free(r), shown=status != "settlement_unknown"
                )
                if found:
                    return f"{label}: channel {cid}: {found}", rid
    for cid, book in books.items():
        if book["out"] > book["in"]:
            return (
                f"{label}: channel {cid} paid out {book['out']} {book['currency']} (settled and back), "
                f"more than its deposits ({book['in']})",
                book["last"],
            )
    return None


def _entered(book: dict, side: str, amount: dict) -> str | None:
    """Add a receipt's amount to its channel's book, on the side given ("in" or "out"); return what is wrong with
    it, to follow the channel's name in an error, or None."""
    try:
        value = Decimal(str(amount.get("amount")))
    except InvalidOperation:
        return ": an amount isn't a decimal"
    if not value.is_finite():  # "sNaN" and "Infinity" read as decimals, but aren't sums
        return ": an amount isn't a decimal"
    if book["currency"] not in (None, amount.get("currency")):
        return " moves money in two currencies"
    try:
        with localcontext(EXACT):  # whatever precision the host set
            total = book[side] + value
    except ArithmeticError:  # beyond what a decimal context adds (1e999999999)
        return ": an amount is too large to add up"
    book["currency"], book[side] = amount.get("currency"), total
    return None


def _free(r: dict) -> bool:
    """Whether a request asked for nothing: its voucher is for the running total as it was."""
    try:
        return Decimal(str(dict_at(dict_at(r, "offer"), "amount").get("amount"))) == 0
    except InvalidOperation:
        return False


def _requested(seen: dict, key: tuple, detail: dict, what: str, *, free: bool, shown: bool) -> str | None:
    """Check a request's running total against the last one shown accepted, which is what the payer adds each price to:
    a request that was lost, or not shown accepted, moves nothing on."""
    try:
        n = int(detail["cumulativeAmount"])
    except (TypeError, ValueError, OverflowError):
        return f"a running total isn't a number ({detail['cumulativeAmount']!r})"
    if key in seen and (n < seen[key] if free else n <= seen[key]):
        return f"the {what} don't rise ({n} after {seen[key]})"
    if shown:
        # The seller's word: one that isn't a number shows nothing
        with suppress(KeyError, TypeError, ValueError, OverflowError):
            taken = int(detail["acceptedCumulative"])
            if taken <= n:  # nor does one over what was signed
                seen[key] = max(taken, seen.get(key, taken))
    return None


def _rises(seen: dict, key: tuple, value: Any, what: str) -> str | None:
    try:
        n = int(value)
    except (TypeError, ValueError, OverflowError):
        return f"a running total isn't a number ({value!r})"
    if key in seen and n <= seen[key]:
        return f"the {what} don't rise ({n} after {seen[key]})"
    seen[key] = n
    return None
