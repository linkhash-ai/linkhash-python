"""Look up money that came back on a payment outside Provo: refunds, chargebacks, returns and credits.

Provo writes no receipts for these, since the merchant or card network acts, not the agent. `check_refunds()` reads
them, read-only, from each rail that exposes them: card issuers, UCP orders, and ACP orders from the merchant's
webhook. x402 and MPP expose nothing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, localcontext
from typing import TYPE_CHECKING, cast

from ..spec.models import EXACT
from ..spec.receipt import as_dict

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    import httpx
    from lithic import Lithic
    from stripe import StripeClient

    from ..spec.receipt import Receipt


@dataclass(frozen=True, kw_only=True)
class MoneyBack:
    """Money a rail reports coming back on a settled payment.

    Attributes:
        receipt_id: The receipt of the payment it came back on.
        rail: The payment's rail.
        kind: `"refund"`, `"dispute"` (a chargeback), `"return"`, `"credit"`, or the rail's own term.
        reference: The rail's id for it.
        status: The rail's own status word.
        amount: What came back, or for an open dispute what is contested, as a Money dict. None when the rail
            doesn't say.
        final: True when the money came back for good (a completed refund, a won dispute). An open or lost
            dispute isn't final.
        via: Where it was read: `"issuer"`, `"order"` or `"webhook"`.
    """

    receipt_id: str
    rail: str
    kind: str
    reference: str
    status: str
    amount: dict | None
    final: bool
    via: str


@dataclass(frozen=True)
class RefundReport:
    """What `check_refunds()` found.

    Attributes:
        found: Everything that came back on the settled payments.
        unchecked: `(receipt id, reason)` for each settled payment it couldn't ask about.
    """

    found: list[MoneyBack] = field(default_factory=list)
    unchecked: list[tuple[str, str]] = field(default_factory=list)

    def credits(self) -> dict[str, dict]:
        """Return what came back for good on each payment, as `{receipt id: Money dict}`.

        This is the form `policy(credits=...)` and the mandate checks take. For each payment, amounts in a currency
        other than the first one seen are left out.
        """
        out: dict[str, dict] = {}
        for m in self.found:
            if not m.final or not m.amount:
                continue
            have = out.get(m.receipt_id)
            if have and have["currency"] != m.amount["currency"]:
                continue
            with localcontext(EXACT):  # whatever precision the caller's context set
                total = Decimal(str(have["amount"])) if have else Decimal(0)
                total += Decimal(str(m.amount["amount"]))
                out[m.receipt_id] = {"amount": format(total.normalize(), "f"), "currency": m.amount["currency"]}
        return out


def check_refunds(
    receipts: Iterable[Receipt | dict],
    *,
    stripe_client: StripeClient | None = None,
    lithic_client: Lithic | None = None,
    ucp_http: httpx.Client | None = None,
    acp_orders: dict | None = None,
    progress: Callable[[dict], object] | None = None,
) -> RefundReport:
    """Ask each settled receipt's rail what money came back on it. Read-only; makes no receipt.

    A rail with no client given, or one that exposes nothing (x402, MPP), is listed in `unchecked` with the reason.

    Args:
        receipts: The receipts, as `Receipt` objects or dicts.
        stripe_client: A Stripe client, for card payments issued by Stripe Issuing.
        lithic_client: A Lithic client, for card payments issued by Lithic.
        ucp_http: An httpx client for UCP businesses; each order is read with `GET /orders/{id}`.
        acp_orders: The ACP orders the merchants' order webhooks sent you, as `{order_id: order}`. ACP has no call
            to read an order.
        progress: Called with a dict after each settled receipt is looked up, for a display:
            `{"receiptId", "result": "checked", "found": [MoneyBack, ...]}` or
            `{"receiptId", "result": "unchecked", "why"}`.

    Returns:
        The report.
    """
    report = RefundReport()

    def checked(rid: str, found: list) -> None:
        report.found.extend(found)
        if progress is not None:
            progress({"receiptId": rid, "result": "checked", "found": list(found)})

    def unchecked(rid: str, why: str) -> None:
        report.unchecked.append((rid, why))
        if progress is not None:
            progress({"receiptId": rid, "result": "unchecked", "why": why})

    clients = {"stripe": stripe_client, "lithic": lithic_client}
    chain = [as_dict(r) for r in receipts]
    for r in chain:
        if (r.get("outcome") or {}).get("status") != "settled":
            continue
        d, rid = r.get("railDetail") or {}, cast("str", r.get("receiptId"))
        rail = d.get("rail")
        try:
            if rail == "card":
                issuer = str(d.get("issuer"))
                client = clients.get(issuer)
                if client is None:
                    unchecked(rid, f"card: no {issuer} client given")
                    continue
                from ..rails.card import issuer_for, money_back_with

                found = money_back_with(issuer_for(issuer, client), r, chain)
            elif rail == "ucp":
                if ucp_http is None:
                    unchecked(rid, "ucp: no httpx client given")
                    continue
                from ..rails.ucp import money_back as ucp_money_back

                found = ucp_money_back(r, http=ucp_http)
            elif rail == "acp":
                order = (acp_orders or {}).get(d.get("orderId"))
                if order is None:
                    unchecked(rid, "acp: no order from the merchant's webhook (ACP has no call to read one)")
                    continue
                from ..rails.acp import money_back as acp_money_back

                found = acp_money_back(r, order=order)
            else:
                unchecked(rid, f"{rail}: the rail exposes no refunds")
                continue
        except Exception as e:  # unreachable or refused: the rail can't say now
            unchecked(rid, f"{rail}: couldn't read it ({type(e).__name__})")
            continue
        checked(rid, found)
    return report
