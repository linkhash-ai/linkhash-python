"""Turn a card's charges, as any issuer reports them, into a payment outcome."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from ..._adapters.block._receipts import fiat
from ...spec.models import Money
from ...spec.outcome import ErrorCode, FinalityClass, Outcome, PendingReason, Stage, Status
from ._common import CAPTURE_WINDOW, Charge

if TYPE_CHECKING:
    from ._issuer import Issuer


def charges_outcome(
    charges: list[Charge] | None, currency: str | None, detail: dict, *, keep_open: bool = False
) -> Outcome:
    """Return the outcome of every charge the merchant made on the card during the block.

    The payment is settled for all it captured once no approved authorization is still open, and pending while one
    is. It failed when nothing was approved, or when nothing approved was captured. No charge at all is `cancelled`,
    or `pending` with `keep_open`. Section 10.3 of the outcome vocabulary (specs/provo-outcome-vocabulary.md) defines
    these.

    Args:
        charges: The charges made during the block, or None for none.
        currency: The card's currency, used when a charge doesn't name one.
        detail: The receipt's `railDetail`, filled in place.
        keep_open: Treat no charge yet as `pending` rather than `cancelled`.
    """
    charges = sorted(charges or [], key=lambda c: c.created or 0)
    detail["authorizations"] = len(charges)
    if not charges:
        if keep_open:
            return _pending_capture(datetime.now(UTC) + CAPTURE_WINDOW)
        return Outcome(status=Status.CANCELLED, stage=Stage.VALIDATE, finality_class=FinalityClass.NONE)
    approved = [c for c in charges if c.approved]
    if not approved:
        c = charges[-1]
        _describe(detail, c)
        detail["declineReason"] = c.decline_reason
        code = c.decline_code or ErrorCode.COUNTERPARTY_REJECTED
        return Outcome.failed(code, Stage.AUTHORIZE, message=f"declined by the issuer ({c.decline_reason})")
    detail["authorizationIds"] = ",".join(c.id for c in approved)[:256]  # every one this purchase made
    captured = [c for c in approved if c.captured_minor is not None]
    still_open = [c for c in approved if c.captured_minor is None and c.state != "released"]
    if still_open:  # authorized, or closed with no capture listed yet: more may be captured
        _describe(detail, still_open[-1])
        return _pending_capture(datetime.now(UTC) + CAPTURE_WINDOW)
    if captured:
        c = captured[-1]
        _describe(detail, c)
        total = sum(x.captured_minor or 0 for x in captured)  # each of them has one
        ids = [i for x in captured for i in x.capture_ids]
        detail.update(captureIds=",".join(ids)[:256] or None, capturedMinor=total)
        amount = Money(**fiat(total, c.currency or currency or ""))
        return Outcome.settled(c.id, amount, finality_class=FinalityClass.REVERSIBLE_WINDOW)
    c = approved[-1]  # voided or expired without a capture: nothing moved
    _describe(detail, c)
    return Outcome.failed(
        ErrorCode.COUNTERPARTY_REJECTED, Stage.SETTLE, message=f"authorization {c.issuer_status}, never captured"
    )


def _describe(detail: dict, c: Charge) -> None:
    detail.update(
        authorizationId=c.id,
        authorizationStatus=c.issuer_status,
        approved=c.approved,
        merchantName=c.merchant_name,
        merchantCategory=c.merchant_category,
        merchantNetworkId=c.merchant_network_id,
    )


def _pending_capture(expires: datetime) -> Outcome:
    return Outcome(
        status=Status.PENDING,
        stage=Stage.AUTHORIZE,
        finality_class=FinalityClass.NONE,
        pending_reason=PendingReason.COUNTERPARTY,
        expires_at=expires,
    )


def _issue_failure(e: BaseException | None, detail: dict, issuer: Issuer) -> Outcome:
    """Return the outcome when issuing or limiting the card failed, so nothing could be paid."""
    if e is None:
        return Outcome.failed(ErrorCode.VALIDATION_FAILED, Stage.VALIDATE, message="no card was issued")
    name = type(e).__name__
    detail.update(errorType=name, errorCode=getattr(e, "code", None), errorMessage=str(e)[:512])
    if name in issuer.refused_key:
        return Outcome.failed(
            ErrorCode.RAIL_NOT_CONFIGURED, Stage.VALIDATE, message=f"{issuer.label} refused the API key"
        )
    if name in issuer.unavailable:
        why = f"{issuer.label} was unavailable; no card issued"
        return Outcome.failed(ErrorCode.RAIL_UNAVAILABLE, Stage.VALIDATE, message=why)
    return Outcome.failed(ErrorCode.VALIDATION_FAILED, Stage.VALIDATE, message=f"the card wasn't issued ({name})")
