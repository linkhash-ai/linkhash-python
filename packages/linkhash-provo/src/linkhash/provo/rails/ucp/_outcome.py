"""`checkout_outcome()`: map a UCP checkout's state to the outcome its receipt records."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from ..._internal._checkout import _unknown, expiry, in_offer_s_currency
from ..._internal.block._receipts import fiat
from ...spec.models import Money, holdable
from ...spec.outcome import ErrorCode, FinalityClass, Outcome, PendingReason, Stage, Status
from . import _models as models
from ._common import MESSAGE_CODES, NOT_PLACED, PENDING_WINDOW, THREE_DS

if TYPE_CHECKING:
    from ucp_sdk.models.schemas.shopping.checkout import Checkout


def checkout_outcome(
    c: dict, offer: dict | None, detail: dict, finality: FinalityClass = FinalityClass.REVERSIBLE_WINDOW
) -> Outcome:
    """Map a checkout, as the business returned it, to the outcome its receipt records.

    The mapping follows the outcome vocabulary (specs/provo-outcome-vocabulary.md, section 5, and section 10.3 for
    cards). The checkout is read through UCP's SDK. A reply that is neither a checkout nor UCP's error response
    can't say what happened, so it is `settlement_unknown`.

    Args:
        c: The checkout as the business returned it (parsed JSON).
        offer: The receipt's offer, whose amount is used when the business completes it in another currency.
        detail: The receipt's `railDetail`, which this fills in (status, order, message code).
        finality: How final a completed checkout is.

    Returns:
        The outcome.
    """
    detail["ucpStatus"] = (c.get("ucp") or {}).get("status") if isinstance(c, dict) else None
    checkout, why = models.checkout(c)
    if checkout is None or detail["ucpStatus"] == "error":  # no checkout to act on
        messages = _messages(c)
        if checkout is None and messages is None:  # neither a checkout nor a refusal: it can't be told
            return _unknown(ErrorCode.RAIL_UNAVAILABLE, f"the business's reply isn't a UCP checkout ({why})")
        code = _message(c, detail)
        error, stage = MESSAGE_CODES.get(code or "", (ErrorCode.VALIDATION_FAILED, Stage.VALIDATE))
        return Outcome.failed(error, stage, message=code or "the business returned no checkout")
    status = checkout.status
    detail["sessionStatus"] = status
    order = checkout.order
    if order is not None:
        detail.update(orderId=order.id, orderUrl=str(order.permalink_url))
    if status == "completed":
        if order is None:
            return _unknown(ErrorCode.RAIL_UNAVAILABLE, "completed, but no order was returned")
        total = holdable(fiat(_total_of(checkout), checkout.currency))
        if total is not None and in_offer_s_currency(total, offer) is None:
            total = (offer or {}).get("amount")
        if total is None:
            return _unknown(ErrorCode.RAIL_UNAVAILABLE, "completed, but its total can't be read", order.id)
        return Outcome.settled(order.id, Money(**total), finality_class=finality)
    three_ds = next(iter((checkout.actions or {}).get(THREE_DS) or []), None)
    if status in ("complete_in_progress", "requires_escalation") and three_ds is not None:
        return _pending(PendingReason.PAYER_ACTION, "3ds", (three_ds.config or {}).get("url"), checkout)
    if status == "requires_escalation":
        _message(c, detail)
        url = str(checkout.continue_url) if checkout.continue_url else None
        return _pending(PendingReason.PAYER_ACTION, "escalation", url, checkout)
    if status == "complete_in_progress":
        return _pending(PendingReason.COUNTERPARTY, None, None, checkout)
    if status == "canceled":
        return Outcome.failed(ErrorCode.COUNTERPARTY_REJECTED, Stage.AUTHORIZE, message="the checkout was canceled")
    if status not in NOT_PLACED:  # one a newer UCP's SDK declares, that Provo doesn't read yet: it can't say
        return _unknown(
            ErrorCode.RAIL_UNAVAILABLE, f"a checkout status Provo doesn't read ({status}): it may have charged"
        )
    code = _message(c, detail)  # incomplete, ready_for_complete: complete didn't place the order
    if code is not None:
        error, stage = MESSAGE_CODES.get(code, (ErrorCode.VALIDATION_FAILED, Stage.VALIDATE))
        if error is ErrorCode.COUNTERPARTY_REJECTED and (over := _over_limit(checkout, detail, code)):
            return over
        return Outcome.failed(error, stage, message=code)
    return Outcome.failed(ErrorCode.VALIDATION_FAILED, Stage.VALIDATE, message=f"not completed (status {status})")


def _total_of(checkout: Checkout) -> int:
    """Return a checkout's total in minor units, from its one `total` entry (UCP's schema requires it)."""
    return next(int(t.amount) for t in checkout.totals if t.type == "total")


def _over_limit(checkout: Checkout, detail: dict, code: str) -> Outcome | None:
    """Return limit_exceeded when a failed payment's total is over the token's usage limit, else None.

    UCP's payment_failed doesn't say why, but the receipt holds both amounts, so the agent's own limit is named."""
    total, most = _total_of(checkout), detail.get("tokenMaxMinor")
    same = str(detail.get("tokenCurrency") or "").lower() == checkout.currency.lower()
    if isinstance(most, int) and total > most and same:
        why = f"{code}: the total ({total}) is over the payment token's limit ({most}), in minor units"
        return Outcome.failed(ErrorCode.LIMIT_EXCEEDED, Stage.AUTHORIZE, message=why)
    return None


def _messages(body: object) -> list | None:
    """Return the messages a checkout or an error response carries; None when the body is neither."""
    checkout, _ = models.checkout(body)
    if checkout is not None:
        return list(checkout.messages or [])
    refused = models.error(body)
    return list(refused.messages) if refused is not None else None


def _message(body: object, detail: dict) -> str | None:
    """Return the first error message's code, recording it in `detail` with its severity; None when there is none."""
    for m in _messages(body) or []:
        if m.type == "error":
            detail.update(messageCode=m.code, messageSeverity=m.severity, messageText=m.content[:256])
            return m.code
    return None


def _pending(reason: PendingReason, action: str | None, url: str | None, checkout: Checkout) -> Outcome:
    expires = checkout.expires_at or datetime.now(UTC) + PENDING_WINDOW
    return Outcome(
        status=Status.PENDING,
        stage=Stage.AUTHORIZE,
        finality_class=FinalityClass.NONE,
        pending_reason=reason,
        expires_at=expires,
        action_descriptor={"type": action, "url": url} if reason is PendingReason.PAYER_ACTION else None,
    )


def _offer(body: dict, detail: dict) -> dict | None:
    """Return what a checkout offers (its total, in its currency); None when the body isn't a checkout."""
    checkout, _ = models.checkout(body)
    if checkout is None or not checkout.currency or _total_of(checkout) < 0:
        return None
    total = _total_of(checkout)
    detail.update(currency=checkout.currency, totalMinor=total)
    return {
        "amount": fiat(total, checkout.currency),
        "offerRef": checkout.id,
        "expires": expiry(body),  # as the business wrote it
        "network": None,  # a checkout settles on no network of its own (the receipt format says null)
        "payTo": None,
    }
