"""`money_back()`: read what came back on a UCP order (refunds, returns, disputes, credits) with Get Order.

Read-only. These adjustments don't go through Provo, so they get no receipt."""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import quote

from ..._adapters._http import business_endpoint
from ..._adapters._money_back import MoneyBack
from ..._adapters.block._receipts import fiat
from ...spec.receipt import as_dict
from . import _models as models

if TYPE_CHECKING:
    import httpx

    from ...spec.receipt import Receipt

NOT_MONEY = ("credit",)  # store credit: value at the business, not money back to the payer


def money_back(receipt: Receipt | dict, *, http: httpx.Client) -> list[MoneyBack]:
    """Read a settled UCP order's adjustments from the business, with UCP's Get Order.

    Get Order is `GET {REST endpoint}/orders/{id}`. A checkout made over REST names its endpoint (the session URL).
    One made over MCP doesn't, so the endpoint is read from the business's profile, at `/.well-known/ucp` under
    `railDetail.business`. UCP's totals are signed: money returned to the buyer is negative.

    Args:
        receipt: The settled UCP receipt, as a `Receipt` or a dict.
        http: An `httpx.Client` to ask the business through.

    Returns:
        One `MoneyBack` per adjustment. Store credit is listed but never `final`, since it isn't money back to
        the payer.

    Raises:
        ValueError: The receipt isn't a settled UCP order, or the business's answer or profile can't be read.
        httpx.HTTPStatusError: The business answered with an error status.
    """
    d = as_dict(receipt)
    detail = d.get("railDetail") or {}
    order_id, session_url = detail.get("orderId"), detail.get("sessionUrl")
    if d["outcome"]["status"] != "settled" or not order_id:
        raise ValueError("only a settled UCP order (railDetail.orderId) has adjustments to read")
    base = session_url.split("/checkout-sessions")[0] if session_url else _rest_endpoint(http, detail.get("business"))
    response = http.get(f"{base}/orders/{quote(str(order_id), safe='')}")
    response.raise_for_status()
    order, why = models.order(response.json())
    if order is None:
        raise ValueError(f"the business's answer isn't a UCP order ({why})")
    out = []
    for a in order.adjustments or []:
        total = next((int(t.amount) for t in a.totals or [] if t.type == "total"), None)
        back = -total if total is not None and total < 0 else None
        final = a.status == "completed" and back is not None and a.type not in NOT_MONEY
        amount = fiat(back, order.currency) if back is not None else None
        out.append(
            MoneyBack(
                receipt_id=d["receiptId"],
                rail="ucp",
                kind=a.type,
                reference=a.id,
                status=a.status,
                amount=amount,
                final=final,
                via="order",
            )
        )
    return out


def _rest_endpoint(http: httpx.Client, business: str | None) -> str:
    """Return the business's REST endpoint, where Get Order is, from its profile. For checkouts made over MCP."""
    if not business:
        raise ValueError("the receipt names no business (railDetail.business) to find its profile")
    answer = http.get(f"{business.rstrip('/')}/.well-known/ucp")
    answer.raise_for_status()
    profile, why = models.profile(answer.json())
    if profile is None:
        raise ValueError(f"the business's profile isn't a UCP business profile ({why})")
    services = profile.ucp.services.get("dev.ucp.shopping") or []
    rest = next((str(x.endpoint) for x in services if x.transport == "rest" and x.endpoint is not None), None)
    if not rest:
        raise ValueError("the business's profile offers no REST endpoint, where UCP's Get Order is")
    if business_endpoint(rest, business) is None:  # your client carries your auth=: only to the business's own host
        raise ValueError(f"the business's profile names a REST endpoint off its own host, or not over https: {rest}")
    return rest.rstrip("/")
