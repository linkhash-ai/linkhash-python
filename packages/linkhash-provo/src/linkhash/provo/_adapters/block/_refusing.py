"""A refusal as a receipt: the outcome a refusal becomes, the error it raises, and what was refused before."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...spec.outcome import ErrorCode, FinalityClass, Outcome, PendingReason, Stage, Status
from ._errors import APPROVAL_WINDOW, ApprovalRequired, MandateViolation, PolicyBlocked, PolicyUnavailable

if TYPE_CHECKING:
    from ._block_state import BlockState

    pass


def unknown(code: ErrorCode, stage: Stage, message: str, ref: str | None = None) -> Outcome:
    """A settlement_unknown outcome: sent, but the result can't be told yet.

    Reconcile it within the outcome vocabulary's window."""
    o = Outcome.settlement_unknown(code, stage, message=message)  # its receipt sets reconcileBy, from its finalAt
    o.rail_reference = ref
    return o


def refused_outcome(state: BlockState) -> Outcome | None:
    """The outcome when the block's payment was stopped before signing: failed (policy_unavailable, retry_later) when
    a policy's engine couldn't answer, policy_blocked when it was refused, pending for a person's approval
    (human_approval) when a policy asked, else None."""
    from .. import _ceiling

    if state.unavailable:
        return Outcome.failed(ErrorCode.POLICY_UNAVAILABLE, Stage.VALIDATE, message=state.denied)
    if _ceiling.stopped(state):
        return _ceiling.outcome(state)
    if state.denied:
        return Outcome.policy_blocked(decision_id=state.denied_id, message=state.denied)
    if state.asked:
        from datetime import UTC, datetime

        from linkhash.core.times import parse_rfc3339

        offer = (state.decided or {}).get("offer") or {}
        try:
            expires = parse_rfc3339(offer["expires"]) if offer.get("expires") else None
        except (TypeError, ValueError):
            expires = None
        return Outcome(
            status=Status.PENDING,
            stage=Stage.VALIDATE,
            finality_class=FinalityClass.NONE,
            pending_reason=PendingReason.HUMAN_APPROVAL,
            expires_at=expires or datetime.now(UTC) + APPROVAL_WINDOW,
            decision_id=state.asked_id,
        )
    return None


def refusal(state: BlockState) -> PolicyBlocked | ApprovalRequired:
    """The error for a payment stopped before signing: MandateViolation when the user's mandate refused it,
    ApprovalRequired when a policy asked, PolicyUnavailable when a policy's engine couldn't answer, else
    PolicyBlocked."""
    from .. import _ceiling

    if state.unavailable:
        return PolicyUnavailable(state.denied)
    if _ceiling.stopped(state):
        return _ceiling.PriceExceeded(state.denied)
    if state.asked and not state.denied:
        return ApprovalRequired(state.asked)
    reason = state.denied or "refused"
    return MandateViolation(reason) if state.denied_by == "mandate" else PolicyBlocked(reason)


def refused_before(state: BlockState) -> bool:
    """The block's one payment attempt was already refused or stopped before paying:
    a retry in the same block isn't made (its receipt would misstate it)."""
    return bool(state.denied or state.asked or state.refused or state.aborted is not None)
