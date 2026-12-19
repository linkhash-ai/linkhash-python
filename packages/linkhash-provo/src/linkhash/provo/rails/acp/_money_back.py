"""Read what came back on an ACP order: refunds, returns, disputes and credits.

ACP has no call to read an order. The merchant sends it whole in its order webhook, so you pass the order you
received. Read-only: these don't go through Provo, so they get no receipt.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..._adapters._money_back import MoneyBack
from ..._adapters.block._receipts import fiat
from ...spec.receipt import as_dict

if TYPE_CHECKING:
    from ...spec.receipt import Receipt

NOT_MONEY = ("credit",)  # store credit: value at the merchant, not money back to the payer


def money_back(receipt: Receipt | dict, *, order: dict) -> list[MoneyBack]:
    """Read a settled ACP order's adjustments from the order its merchant sent.

    Store credit is listed but never final: it is value at the merchant, not money back to the payer.

    Args:
        receipt: The settled ACP receipt.
        order: The full order from the merchant's order webhook (`order_create` or `order_update`).

    Returns:
        One `provo.MoneyBack` per adjustment. Its amount is what was credited to the buyer.

    Raises:
        ValueError: The receipt isn't a settled ACP order, or the order is another one.
    """
    d = as_dict(receipt)
    order_id = (d.get("railDetail") or {}).get("orderId")
    if d["outcome"]["status"] != "settled" or not order_id:
        raise ValueError("only a settled ACP order (railDetail.orderId) has adjustments to read")
    if order.get("id") not in (None, order_id):
        raise ValueError(f"that's order {order.get('id')}, not this receipt's ({order_id})")
    out = []
    for a in order.get("adjustments") or []:
        minor = a.get("amount")
        currency = a.get("currency") or d["amountSettled"]["currency"]
        kind, status = str(a.get("type") or ""), str(a.get("status") or "")
        back = int(minor) if isinstance(minor, int) and minor > 0 else None
        final = status == "completed" and back is not None and kind not in NOT_MONEY
        amount = fiat(back, currency) if back is not None else None
        out.append(
            MoneyBack(
                receipt_id=d["receiptId"],
                rail="acp",
                kind=kind,
                reference=str(a.get("id")),
                status=status,
                amount=amount,
                final=final,
                via="webhook",
            )
        )
    return out
