"""The outcome vocabulary's error codes and retry actions, in one table the builder and the verifier both read.

Each code has the stages it can occur at and its `retryAction`. `retryable` follows from the action: it is true
only for actions that retry with the same key. A timeout or `rail_unavailable` at submit or later is not `failed`
but `settlement_unknown`, whose action is `reconcile_first`. See sections 7 and 8 of the outcome vocabulary
(specs/provo-outcome-vocabulary.md).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

__all__ = [
    "CODES",
    "ErrorCode",
    "RETRYABLE_ACTIONS",
    "RetryAction",
    "Row",
]


class ErrorCode(StrEnum):
    """An error code from the outcome vocabulary: what went wrong.

    Each code has the stages it can occur at and a retry action (see `RetryAction`).
    """

    VALIDATION_FAILED = "validation_failed"
    UNSUPPORTED_CAPABILITY = "unsupported_capability"
    RAIL_NOT_CONFIGURED = "rail_not_configured"
    CREDENTIAL_INVALID = "credential_invalid"
    CREDENTIAL_EXPIRED = "credential_expired"
    PRICE_EXCEEDED = "price_exceeded"
    POLICY_DENIED = "policy_denied"
    POLICY_UNAVAILABLE = "policy_unavailable"
    COUNTERPARTY_REJECTED = "counterparty_rejected"
    INSUFFICIENT_FUNDS = "insufficient_funds"
    LIMIT_EXCEEDED = "limit_exceeded"
    RAIL_UNAVAILABLE = "rail_unavailable"
    TIMEOUT = "timeout"


class RetryAction(StrEnum):
    """What to do after an error: retry with the same key, after a window, later, reconcile first, and so on."""

    RETRY_SAME_KEY = "retry_same_key"
    RETRY_AFTER_WINDOW = "retry_after_window"
    RETRY_LATER = "retry_later"
    REQUEST_NEW_CHALLENGE = "request_new_challenge"
    FIX_REQUEST = "fix_request"
    FIX_CONFIGURATION = "fix_configuration"
    CHANGE_RAIL = "change_rail"
    RAISE_CEILING_OR_ABORT = "raise_ceiling_or_abort"
    ESCALATE_HUMAN = "escalate_human"
    RECONCILE_FIRST = "reconcile_first"


RETRYABLE_ACTIONS = frozenset({RetryAction.RETRY_SAME_KEY, RetryAction.RETRY_AFTER_WINDOW, RetryAction.RETRY_LATER})


@dataclass(frozen=True)
class Row:
    """One error code's row of the table: the stages it occurs at, and its retry action."""

    stages: frozenset[str]
    action: RetryAction

    @property
    def retryable(self) -> bool:
        """Whether a payment that failed with this code may be tried again."""
        return self.action in RETRYABLE_ACTIONS


def _row(stages: str, action: RetryAction) -> Row:
    return Row(frozenset(stages.split()), action)


# Section 7 of the outcome vocabulary. Where the vocabulary allows a code at more stages than its table lists, both
# are allowed: price_exceeded at validate as well as authorize, and refusals at settle, since a refused settle
# moved nothing.
CODES: dict[ErrorCode, Row] = {
    ErrorCode.VALIDATION_FAILED: _row("validate", RetryAction.FIX_REQUEST),
    ErrorCode.UNSUPPORTED_CAPABILITY: _row("validate", RetryAction.CHANGE_RAIL),
    ErrorCode.RAIL_NOT_CONFIGURED: _row("validate", RetryAction.FIX_CONFIGURATION),
    ErrorCode.CREDENTIAL_INVALID: _row("validate authorize", RetryAction.FIX_CONFIGURATION),
    ErrorCode.CREDENTIAL_EXPIRED: _row("validate authorize", RetryAction.REQUEST_NEW_CHALLENGE),
    ErrorCode.PRICE_EXCEEDED: _row("validate authorize", RetryAction.RAISE_CEILING_OR_ABORT),
    ErrorCode.POLICY_DENIED: _row("validate", RetryAction.ESCALATE_HUMAN),
    ErrorCode.POLICY_UNAVAILABLE: _row("validate", RetryAction.RETRY_LATER),
    ErrorCode.COUNTERPARTY_REJECTED: _row("authorize settle", RetryAction.ESCALATE_HUMAN),
    ErrorCode.INSUFFICIENT_FUNDS: _row("authorize settle", RetryAction.ESCALATE_HUMAN),
    ErrorCode.LIMIT_EXCEEDED: _row("authorize", RetryAction.RETRY_AFTER_WINDOW),
    ErrorCode.RAIL_UNAVAILABLE: _row("validate authorize", RetryAction.RETRY_SAME_KEY),
    ErrorCode.TIMEOUT: _row("validate authorize", RetryAction.RETRY_SAME_KEY),
}


def retry_problem(code: ErrorCode, retry_action: RetryAction, retryable: object) -> str | None:
    """Return what is wrong with a failed outcome's `retryAction` and `retryable` for its code, or None."""
    row = CODES[code]
    if retry_action is not row.action:
        return f"{code.value}'s retryAction is {row.action.value} (POV §7), not {retry_action.value}"
    if retryable is not row.retryable:
        return f"{code.value} is retryable: {str(row.retryable).lower()} (POV §7, §8), not {retryable!r}"
    return None
