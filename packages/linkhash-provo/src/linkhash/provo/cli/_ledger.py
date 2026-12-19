"""`provo ledger`: what was paid, receipt by receipt, then the totals."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from urllib.parse import urlparse

from linkhash.core.parse import dict_at, parse_record

from ..spec._holds import moved_though_failed
from ..spec.channels import inside_deposit
from ..spec.models import EXACT
from ._printable import say

_WINDOW = {"d": "days", "h": "hours", "m": "minutes"}


def ledger_command(lines: list[bytes], line_of: list[int], last: str | None, as_json: bool) -> int:
    """Print each receipt (those within `last`, when given), then the totals; or the receipts as JSON."""
    since = _since(last) if last else None
    receipts = []
    for n, line in zip(line_of, lines, strict=True):
        try:
            receipts.append(parse_record(line))
        except ValueError as e:
            raise ValueError(f"line {n} isn't a receipt ({e}): run provo verify first") from None
    receipts = [r for r in receipts if not since or _created(r) >= since]
    receipts.sort(key=_created)
    if as_json:
        print(json.dumps(receipts, indent=2))  # JSON escapes every control character
        return 0
    spent: dict[str, Decimal] = {}
    held: dict[str, Decimal] = {}  # in payment channels' escrow: deposited, less what was settled from it or came back
    for r in receipts:
        status = str(dict_at(r, "outcome").get("status") or "?")
        settled = _amount(r.get("amountSettled"))
        money = settled or _amount(dict_at(r, "offer").get("amount"))
        amount = f"{money[0]} {money[1]}" if money else "-"
        say(f"{_created(r) or '?'}  {r.get('receiptId')}  {status:<18} {amount:<22} {_counterparty(r)}")
        gone = settled if status == "settled" else money if moved_though_failed(r) else None  # core.holds: what moved
        if gone:
            with localcontext(EXACT):
                spent[gone[1]] = spent.get(gone[1], Decimal(0)) + gone[0]
        sign = {"escrowed": 1, "released": -1}.get(status, -1 if status == "settled" and inside_deposit(r) else 0)
        if sign and settled:
            with localcontext(EXACT):
                held[settled[1]] = held.get(settled[1], Decimal(0)) + sign * settled[0]
    statuses = [dict_at(r, "outcome").get("status") for r in receipts]
    total = ", ".join(f"{v} {c}" for c, v in sorted(spent.items())) or "0"
    summary = f"{len(receipts)} receipts · spent {total} · failed {statuses.count('failed')}"
    if any(held.values()):
        summary += " · held in escrow " + ", ".join(f"{v} {c}" for c, v in sorted(held.items()) if v)
    if statuses.count("policy_blocked"):
        summary += f" · blocked {statuses.count('policy_blocked')}"
    say(summary)
    return 0


def _since(window: str, now: datetime | None = None) -> str:
    """'7d' / '24h' / '90m' -> the RFC 3339 time that long before now (UTC)."""
    unit = window[-1:]
    if unit not in _WINDOW or not window[:-1].isdigit():
        raise ValueError(f"--last takes a number and d, h or m (e.g. 7d), not {window!r}")
    try:
        t = (now or datetime.now(UTC)) - timedelta(**{_WINDOW[unit]: int(window[:-1])})
    except OverflowError:
        raise ValueError(f"--last {window[:40]!r} reaches before the year 1: give a shorter time") from None
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


def _counterparty(r: dict) -> str:
    to = (r.get("intent") or {}).get("to") or {}
    if to.get("url"):
        return urlparse(to["url"]).hostname or to["url"]
    return ((r.get("offer") or {}).get("payTo")) or "?"


def _created(r: dict) -> str:
    created = dict_at(r, "timestamps").get("createdAt")
    return created if isinstance(created, str) else ""


def _amount(money: object) -> tuple[Decimal, str] | None:
    """(amount, currency) of a Money dict, or None when it isn't one."""
    if not isinstance(money, dict) or not isinstance(money.get("currency"), str):
        return None
    try:
        amount = Decimal(str(money.get("amount")))
    except ArithmeticError:
        return None
    return (amount, money["currency"]) if amount.is_finite() else None
