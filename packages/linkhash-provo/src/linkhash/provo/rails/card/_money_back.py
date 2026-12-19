"""Read what came back on a card payment, as its issuer reports it: refunds and disputes (chargebacks).
Read-only, and they get no receipt, since they don't go through Provo.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..._adapters._money_back import MoneyBack
from ..._adapters.block._receipts import fiat
from ...spec.receipt import as_dict

if TYPE_CHECKING:
    from collections.abc import Iterable

    from ...spec.receipt import Receipt
    from ._issuer import Issuer


def money_back_with(issuer: Issuer, receipt: Receipt | dict, receipts: Iterable[Receipt | dict]) -> list[MoneyBack]:
    """Read a settled card payment's refunds and disputes from its issuer.

    Args:
        issuer: The issuer's adapter.
        receipt: The settled card receipt.
        receipts: Your chain, for issuers that don't link a refund to its charge (Lithic).

    Returns:
        One `provo.MoneyBack` per refund and dispute.

    Raises:
        ValueError: The receipt isn't a settled card payment.
    """
    d = as_dict(receipt)
    if d["outcome"]["status"] != "settled" or not d.get("railReference"):
        raise ValueError("only a settled card payment has refunds or disputes to read")
    chain = [as_dict(r) for r in receipts]
    currency = d["amountSettled"]["currency"]
    out = [
        MoneyBack(
            receipt_id=d["receiptId"],
            rail="card",
            kind="refund",
            reference=ref,
            status="settled",
            amount=fiat(abs(int(minor)), currency),
            final=True,
            via="issuer",
        )
        for ref, minor in issuer.refunds(d, chain)
    ]
    for ref, state, minor in issuer.disputes(d):
        amount = fiat(abs(int(minor)), currency) if minor is not None else None
        out.append(
            MoneyBack(
                receipt_id=d["receiptId"],
                rail="card",
                kind="dispute",
                reference=ref,
                status=state,
                amount=amount,
                final=state == "won",
                via="issuer",
            )
        )
    return out
