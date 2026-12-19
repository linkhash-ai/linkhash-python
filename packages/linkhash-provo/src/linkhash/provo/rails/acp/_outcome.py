"""Turn an ACP checkout session's state into a payment outcome."""

from __future__ import annotations

from datetime import UTC, datetime

from ..._adapters._checkout import _unknown, _when
from ..._adapters.block._receipts import fiat
from ...spec.models import Money
from ...spec.outcome import ErrorCode, FinalityClass, Outcome, PendingReason, Stage, Status
from ._common import MESSAGE_CODES, NOT_PLACED, PENDING, PENDING_WINDOW, _total


def session_outcome(s: dict, offer: dict | None, detail: dict) -> Outcome:
    """Return the outcome a checkout session's state implies.

    A completed session with an order is settled, and stays reversible. A session waiting on the buyer or the merchant
    is pending. A canceled or expired one, or one with an error message, failed. A status ACP doesn't define is
    `settlement_unknown`, since it may have charged. Sections 5 and 10.3 of the outcome vocabulary
    (specs/provo-outcome-vocabulary.md) define these.

    Args:
        s: The checkout session, as the merchant returned it.
        offer: The receipt's offer, whose amount is used when the session gives no total.
        detail: The receipt's `railDetail`, filled in place.
    """
    status = s.get("status")
    detail["sessionStatus"] = status
    order = s.get("order") or {}
    if order.get("id"):
        detail.update(orderId=order["id"], orderStatus=order.get("status"))
    if status == "completed" and order.get("id"):
        total = _total(s)
        amount = Money(**fiat(total, s["currency"])) if total is not None and s.get("currency") else None
        if amount is None and offer is not None:
            amount = Money(**offer["amount"])
        if amount is None:
            return _unknown(ErrorCode.RAIL_UNAVAILABLE, "completed, but no total was given", order["id"])
        return Outcome.settled(order["id"], amount, finality_class=FinalityClass.REVERSIBLE_WINDOW)
    if status == "completed":
        return _unknown(ErrorCode.RAIL_UNAVAILABLE, "completed, but no order was returned")
    if status in PENDING:
        reason, action = PENDING[status]
        return _pending(reason, action, s)
    if status == "canceled":
        return Outcome.failed(
            ErrorCode.COUNTERPARTY_REJECTED, Stage.AUTHORIZE, message="the merchant canceled the checkout"
        )
    if status == "expired":
        return Outcome.failed(ErrorCode.CREDENTIAL_EXPIRED, Stage.VALIDATE, message="the checkout session expired")
    if status not in NOT_PLACED:
        why = f"a session status ACP doesn't define ({status}): it may have charged"
        return _unknown(ErrorCode.RAIL_UNAVAILABLE, why)
    for m in s.get("messages") or []:
        if not isinstance(m, dict) or m.get("type") != "error":
            continue
        detail.update(messageCode=m.get("code"), messageText=str(m.get("content") or "")[:256])
        mapped = MESSAGE_CODES.get(str(m.get("code")), (ErrorCode.VALIDATION_FAILED, Stage.VALIDATE))
        if mapped is None:
            return _pending(PendingReason.PAYER_ACTION, "3ds", s)
        if mapped[0] is ErrorCode.COUNTERPARTY_REJECTED and (over := _over_limit(s, detail, m.get("code"))):
            return over
        code, stage = mapped
        return Outcome.failed(code, stage, message=m.get("code"))
    return Outcome.failed(ErrorCode.VALIDATION_FAILED, Stage.VALIDATE, message=f"not completed (status {status})")


def _over_limit(s: dict, detail: dict, code: object) -> Outcome | None:
    """Return a failed `limit_exceeded` outcome for a decline of a total over the delegated allowance, else None.

    The agent's own limit refused it, whatever the merchant called it. ACP has no code that says so, but the receipt
    holds both amounts.
    """
    total, most = _total(s), detail.get("allowanceMaxMinor")
    same = str(detail.get("allowanceCurrency") or "").lower() == str(s.get("currency") or "").lower()
    if isinstance(most, int) and total is not None and total > most and same:
        why = f"{code}: the total ({total}) is over the delegated allowance ({most}), in minor units"
        return Outcome.failed(ErrorCode.LIMIT_EXCEEDED, Stage.AUTHORIZE, message=why)
    return None


def _pending(reason: PendingReason, action: str | None, s: dict) -> Outcome:
    expires = _when(s.get("expires_at")) or datetime.now(UTC) + PENDING_WINDOW
    descriptor = None
    if reason is PendingReason.PAYER_ACTION:
        url = next((x.get("url") for x in s.get("links") or [] if isinstance(x, dict) and x.get("url")), None)
        descriptor = {"type": action, "url": url}
    return Outcome(
        status=Status.PENDING,
        stage=Stage.AUTHORIZE,
        finality_class=FinalityClass.NONE,
        pending_reason=reason,
        expires_at=expires,
        action_descriptor=descriptor,
    )


def _offer(session: dict, detail: dict) -> dict | None:
    total = _total(session)
    if total is None or not session.get("currency"):
        return None
    detail.update(currency=session["currency"], totalMinor=total)
    return {
        "amount": fiat(total, session["currency"]),
        "offerRef": session.get("id"),
        "expires": session.get("expires_at"),
        "network": None,  # a checkout settles on no network of its own: null in the receipt spec
        "payTo": detail.get("allowanceMerchantId"),
    }
