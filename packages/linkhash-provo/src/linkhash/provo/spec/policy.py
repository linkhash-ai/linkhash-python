"""Local policy rules, and what a policy has spent according to its own receipts.

The rules are `max_per_tx`, `max_per_day` (the calendar day in UTC, as card issuers count it), `budget` (a total
over every payment the policy decided) and `merchant_allowlist`. Each limit is in one currency, as the rail reports
it (USD, USDC, pathUSD), with no conversion. A policy with money limits refuses a currency none of them names.

What a policy has spent is counted from the receipts the caller keeps; the library keeps none. Only the policy's own
payments count: receipts with one of its decisions, and what resolves them. docs/limits.md lists what each status
counts.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation, localcontext
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from linkhash.core.parse import dict_at
from linkhash.core.times import parse_rfc3339

from ._holds import moved_though_failed
from .channels import CHANNEL, inside_deposit, is_deposit
from .models import EXACT
from .receipt import as_dict
from .verdicts import policy_ids

if TYPE_CHECKING:
    from .receipt import Receipt

__all__ = [
    "Rules",
    "Spend",
    "VERSION",
    "amounts",
    "money_of",
]

VERSION = 1  # the built-in rules' version, on their decisions (policyVersion)


def amounts(name: str, value: object) -> dict:
    """Return a rule's limits as `{currency: Decimal}`.

    Args:
        name: The rule's name, for error messages.
        value: The limits as given, for example `{"USDC": "20"}`, or None.

    Raises:
        ValueError: `value` isn't a non-empty mapping of currencies to finite, non-negative amounts.
        TypeError: An amount is a float or a bool.
    """
    if value is None:
        return {}
    if not isinstance(value, Mapping) or not value:
        raise ValueError(f'{name} is {{currency: amount}}, e.g. {{"USDC": "20.00"}}: one limit per currency')
    out = {}
    for currency, amount in value.items():
        if not isinstance(currency, str) or not currency.strip() or currency != currency.strip():
            raise ValueError(f"{name}: each currency is a non-empty string, as the rail reports it (USDC, USD)")
        if isinstance(amount, (bool, float)):
            kind = type(amount).__name__
            raise TypeError(f'{name}["{currency}"]: give the amount as a string ("20.00"), not a {kind}')
        try:
            d = amount if isinstance(amount, Decimal) else Decimal(str(amount))
        except InvalidOperation:
            raise ValueError(f'{name}["{currency}"]: {amount!r} isn\'t an amount') from None
        if not d.is_finite() or d < 0:
            raise ValueError(f'{name}["{currency}"]: a limit is a finite amount, 0 or more')
        out[currency] = d
    return out


@dataclass(frozen=True)
class Rules:
    """A local policy's rules: each money limit {currency: Decimal}, and the merchants it pays (None: any)."""

    max_per_tx: dict
    max_per_day: dict
    budget: dict
    merchant_allowlist: frozenset | None

    @classmethod
    def of(
        cls,
        *,
        max_per_tx: Mapping[str, str | Decimal] | None = None,
        max_per_day: Mapping[str, str | Decimal] | None = None,
        budget: Mapping[str, str | Decimal] | None = None,
        merchant_allowlist: Collection[str] | None = None,
    ) -> Rules:
        """Read the rules as given.

        Raises:
            ValueError: A limit or the allowlist is malformed.
            TypeError: An amount is a float or a bool.
        """
        allowlist = None
        if merchant_allowlist is not None:
            if isinstance(merchant_allowlist, str) or not all(
                isinstance(m, str) and m.strip() for m in merchant_allowlist
            ):
                raise ValueError("merchant_allowlist is a list of hosts, URLs or merchant ids")
            allowlist = frozenset(m.strip().lower() for m in merchant_allowlist)
        return cls(
            amounts("max_per_tx", max_per_tx),
            amounts("max_per_day", max_per_day),
            amounts("budget", budget),
            allowlist,
        )

    @property
    def empty(self) -> bool:
        """Whether there are no rules at all."""
        return not (self.max_per_tx or self.max_per_day or self.budget) and self.merchant_allowlist is None

    @property
    def needs_history(self) -> bool:
        """Whether a rule looks back (max_per_day, budget), so the policy needs the caller's receipts."""
        return bool(self.max_per_day or self.budget)

    @property
    def currencies(self) -> frozenset:
        """Every currency a money limit names."""
        return frozenset(self.max_per_tx) | frozenset(self.max_per_day) | frozenset(self.budget)

    def check(self, *, amount: dict | None, to: dict | None, spent: Decimal, today: Decimal) -> list[str]:
        """Return the reasons a payment is refused, or [] when it is allowed.

        Args:
            amount: The most the payment can charge, as a receipt's money dict.
            to: Who it pays (`intent.to`).
            spent: What the policy has counted so far in the amount's currency, payments still running included.
            today: The same, for today (UTC).
        """
        reasons: list[str] = []
        if self.merchant_allowlist is not None and not (merchant_names(to) & self.merchant_allowlist):
            reasons.append("merchant_not_in_allowlist")
        if not self.currencies:
            return reasons
        currency, value = money_of(amount)
        if value is None:
            return [*reasons, "unreadable_amount"]
        if currency not in self.currencies:
            return [*reasons, "currency_mismatch"]
        cap = self.max_per_tx.get(currency)
        if cap is not None and value > cap:
            reasons.append("per_tx_cap")
        with localcontext(EXACT):  # whatever precision the host set
            cap = self.max_per_day.get(currency)
            if cap is not None and today + value > cap:
                reasons += ["daily_cap", f"remaining:{plain(max(cap - today, Decimal(0)))}"]
            cap = self.budget.get(currency)
            if cap is not None and spent + value > cap:
                reasons += ["budget", f"remaining:{plain(max(cap - spent, Decimal(0)))}"]
        return reasons


def explain(rules: Rules, reasons: Iterable[str], amount: dict | None) -> str:
    """Return the reasons a policy refused a payment, in words with their numbers, for a developer to read.

    The receipt keeps the reason codes; this is for the error message, for example
    "0.01 USDC is over max_per_tx 0.005 USDC"."""
    c, value = money_of(amount)
    if c is None or value is None:  # an unreadable amount: its reason says so
        return ""
    have = ", ".join(sorted(rules.currencies))  # never empty: only a policy with money limits says currency_mismatch
    said = []
    for r in reasons:
        if r == "per_tx_cap":
            said.append(f"{plain(value)} {c} is over max_per_tx {plain(rules.max_per_tx[c])} {c}")
        elif r == "daily_cap":
            said.append(f"{plain(value)} {c} would pass max_per_day {plain(rules.max_per_day[c])} {c}")
        elif r == "budget":
            said.append(f"{plain(value)} {c} would pass the budget of {plain(rules.budget[c])} {c}")
        elif r.startswith("remaining:") and said:
            said[-1] += f", {r.split(':', 1)[1]} {c} left"
        elif r == "currency_mismatch":
            said.append(
                f"the payment is in {c}, and the policy counts {have}: nothing is converted (give the policy a "
                f"limit in {c}, or pay in one it counts)"
            )
    return "; ".join(said)


def merchant_names(to: object) -> set:
    """Return what a merchant allowlist matches, lowercased.

    That is `intent.to`'s url, its origin and host, its `merchantId` and its `walletAddress`: only what the agent
    itself named, never the seller's own offer."""
    to = to if isinstance(to, dict) else {}
    names = {str(to[k]).lower() for k in ("merchantId", "walletAddress", "url") if isinstance(to.get(k), str) and to[k]}
    url = to.get("url")
    if isinstance(url, str) and url:
        try:
            u = urlsplit(url)
        except ValueError:
            return names
        if u.hostname:
            names.add(u.hostname.lower())
            if u.scheme:
                names.add(f"{u.scheme}://{u.netloc}".lower())
    return names


def money_of(amount: object) -> tuple[str | None, Decimal | None]:
    """Return (currency, amount) of a receipt's money dict, or (None, None) when it can't be read.

    Args:
        amount: A money dict, `{"amount": "1.50", "currency": "USD"}`, as a receipt holds it.
    """
    if not isinstance(amount, dict) or not isinstance(amount.get("currency"), str):
        return None, None
    try:
        value = Decimal(str(amount.get("amount")))
    except InvalidOperation:
        return None, None
    return (amount["currency"], value) if value.is_finite() and value >= 0 else (None, None)


def plain(d: Decimal) -> str:
    """Return a Decimal as a plain decimal string (0.05 or 12, never 5E-2)."""
    text = format(d, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


@dataclass(frozen=True)
class Spend:
    """What one receipt counts: when (its createdAt), its currency, and its amount (negative for money back)."""

    receipt_id: str
    when: datetime | None
    currency: str
    amount: Decimal


def counted(receipt: dict, credits: dict | None = None) -> Spend | None:
    """Return what one receipt counts on its own, or None when it counts nothing.

    A failed MPP push whose money moved counts too (see `holds`).

    Raises:
        ValueError: The receipt should count but its amount can't be read; counting it as nothing would undercount.
    """
    outcome = dict_at(receipt, "outcome")
    status = outcome.get("status")
    moved = moved_though_failed(receipt)
    if inside_deposit(receipt):
        return None  # a channel's request or settlement: its money moved with the deposit
    if status in ("settled", "escrowed", "released"):
        amount = receipt.get("amountSettled")
    elif status in ("settlement_unknown", "pending"):
        if status == "pending" and outcome.get("pendingReason") == "human_approval":
            return None  # waiting for a person's approval: nothing was signed
        amount = dict_at(receipt, "intent").get("maxMoney")
    elif moved:  # refused after its transfer moved: the seller has the offer's amount
        amount = dict_at(receipt, "offer").get("amount")
    else:
        return None
    currency, value = money_of(amount)
    if currency is None or value is None:
        raise ValueError(f"receipt {receipt.get('receiptId')}: a {status} payment with no readable amount")
    back = (credits or {}).get(receipt.get("receiptId")) if status == "settled" or moved else None
    if back is not None:  # money that came back on it outside Provo (provo.check_refunds)
        back_currency, back_value = money_of(back)
        if back_value is None or back_currency != currency:
            raise ValueError(f"credit for {receipt.get('receiptId')}: a Money dict in {currency}")
        with localcontext(EXACT):
            value = max(value - back_value, Decimal(0))
    when = dict_at(receipt, "timestamps").get("createdAt")
    try:
        at = parse_rfc3339(when) if isinstance(when, str) else None
    except ValueError:
        at = None
    return Spend(str(receipt.get("receiptId")), at, currency, value.copy_negate() if status == "released" else value)


def own(receipts: Iterable[Receipt | dict], policy_id: str) -> list[dict]:
    """Return the policy's own receipts, each as its latest word says.

    These are the receipts with one of its decisions, a receipt that resolves one of them (in place of the one it
    resolves), and a channel's releases when the policy decided every deposit the channel had."""
    rs = [as_dict(r) for r in receipts]
    mine = {r.get("receiptId") for r in rs if policy_id in policy_ids(r)}
    grew = True
    while grew:  # resolutions carry no verdict: follow each back to the receipt it resolves
        grew = False
        for r in rs:
            if r.get("receiptId") not in mine and dict_at(r, "railDetail").get("resolvesReceiptId") in mine:
                mine.add(r.get("receiptId"))
                grew = True
    deposits: dict = {}  # channel -> whether this policy decided each of its deposits
    for r in rs:
        detail = dict_at(r, "railDetail")
        if detail.get(CHANNEL) and is_deposit(r) and "resolvesVia" not in detail:
            deposits.setdefault(detail[CHANNEL], []).append(r.get("receiptId") in mine)
    paid_back = {channel for channel, decided in deposits.items() if all(decided)}
    for r in rs:
        if dict_at(r, "outcome").get("status") == "released" and dict_at(r, "railDetail").get(CHANNEL) in paid_back:
            mine.add(r.get("receiptId"))
    resolved = {dict_at(r, "railDetail").get("resolvesReceiptId") for r in rs if r.get("receiptId") in mine} - {None}
    return [r for r in rs if r.get("receiptId") in mine and r.get("receiptId") not in resolved]


def history(receipts: Iterable[Receipt | dict], policy_id: str, credits: dict | None = None) -> list[Spend]:
    """Return what the policy's own receipts count (see `own()` and `counted()`)."""
    found = (counted(r, credits) for r in own(receipts, policy_id))
    return [s for s in found if s is not None]
