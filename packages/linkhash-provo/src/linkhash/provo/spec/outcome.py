"""A payment's outcome, in the Provo outcome vocabulary 1.0 (specs/provo-outcome-vocabulary.md).

Closed enums for statuses, stages, finality and pending reasons, and the `Outcome` object, which checks on creation
that its fields agree with its status.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from linkhash.core.times import parse_rfc3339, rfc3339

from .error_codes import CODES, RETRYABLE_ACTIONS, ErrorCode, RetryAction, retry_problem
from .models import Money

__all__ = [
    "ALLOWED_STAGES",
    "DEFAULT_RETRY_ACTION",
    "FinalityClass",
    "Outcome",
    "OutcomeError",
    "PendingReason",
    "RECONCILE_WINDOW",
    "Stage",
    "Status",
    "TERMINAL",
]


class Status(StrEnum):
    """A receipt's outcome status: settled, failed, policy_blocked, pending, and the rest."""

    SETTLED = "settled"
    FAILED = "failed"
    POLICY_BLOCKED = "policy_blocked"
    CANCELLED = "cancelled"
    PENDING = "pending"
    SETTLEMENT_UNKNOWN = "settlement_unknown"
    ESCROWED = "escrowed"  # money moved into escrow, held for a counterparty (a payment channel's deposit)
    RELEASED = "released"  # money moved back out of escrow to the payer (what a channel didn't use)


class Stage(StrEnum):
    """The stage of a payment an outcome was reached at: validate, authorize, submit or settle."""

    VALIDATE = "validate"
    AUTHORIZE = "authorize"
    SUBMIT = "submit"
    SETTLE = "settle"


class FinalityClass(StrEnum):
    """How final a payment is: irreversible, reversible within a window, conditional, or none."""

    IRREVERSIBLE = "irreversible"
    REVERSIBLE_WINDOW = "reversible_window"
    CONDITIONAL = "conditional"
    NONE = "none"


class PendingReason(StrEnum):
    """Why a payment is pending: a person's approval, the payer's action, the counterparty, or the network."""

    HUMAN_APPROVAL = "human_approval"
    PAYER_ACTION = "payer_action"
    COUNTERPARTY = "counterparty"
    NETWORK = "network"


# The error codes' table, as the builder and the verifier both read it
DEFAULT_RETRY_ACTION: dict[ErrorCode, RetryAction] = {code: row.action for code, row in CODES.items()}
_RETRYABLE_ACTIONS = RETRYABLE_ACTIONS

TERMINAL = frozenset(
    {Status.SETTLED, Status.FAILED, Status.POLICY_BLOCKED, Status.CANCELLED, Status.ESCROWED, Status.RELEASED}
)  # the statuses that won't change
_TERMINAL = TERMINAL

ALLOWED_STAGES: dict[ErrorCode, set[Stage]] = {code: {Stage(s) for s in row.stages} for code, row in CODES.items()}

RECONCILE_WINDOW = timedelta(minutes=10)


@dataclass
class OutcomeError:
    """An outcome's error: its code, whether to retry, what to do, and an optional message."""

    code: ErrorCode
    retryable: bool
    retry_action: RetryAction
    message: str | None = None

    def to_dict(self) -> dict:
        """Return the error as a receipt's `outcome.error` holds it."""
        d = {
            "code": self.code.value,
            "retryable": self.retryable,
            "retryAction": self.retry_action.value,
        }
        if self.message is not None:
            d["message"] = self.message
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "OutcomeError":
        """Read the error from a receipt's `outcome.error`.

        Args:
            d: The error as a dict.

        Raises:
            KeyError: A field is missing.
            ValueError: A code or retry action isn't one the vocabulary has.
        """
        return cls(
            code=ErrorCode(d["code"]),
            retryable=d["retryable"],
            retry_action=RetryAction(d["retryAction"]),
            message=d.get("message"),
        )


@dataclass(kw_only=True)
class Outcome:
    """A payment's outcome: its status, stage and finality, and the fields its status calls for.

    Build one with the class methods (`settled()`, `failed()`, `policy_blocked()` and the rest), which fill in the
    retry action and finality the outcome vocabulary gives. Creating one checks it, as `validate()` does.

    Raises:
        ValueError: The fields don't agree with the status.
    """

    status: Status
    stage: Stage
    finality_class: FinalityClass
    pending_reason: PendingReason | None = None
    expires_at: datetime | None = None
    action_descriptor: dict | None = None
    error: OutcomeError | None = None
    decision_id: str | None = None
    reconcile_by: datetime | None = None
    rail_reference: str | None = None
    amount_settled: Money | None = None
    rail_detail: dict | None = None

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        """Check that the fields agree with the status, as sections 4 to 6 and 11 of the outcome vocabulary say.

        Raises:
            ValueError: A field the status requires is missing, a field appears with the wrong status, or the stage
                or finality doesn't fit.
        """
        if not isinstance(self.rail_reference, str | None):
            raise ValueError("railReference is a string (POV §4)")
        self._check_iff_fields()
        if self.stage is Stage.VALIDATE and self.finality_class is not FinalityClass.NONE:
            raise ValueError("a validate-stage outcome has finalityClass none (POV §6)")
        check = {
            Status.SETTLED: self._check_settled,
            Status.FAILED: self._check_failed,
            Status.POLICY_BLOCKED: self._check_policy_blocked,
            Status.PENDING: self._check_pending,
            Status.SETTLEMENT_UNKNOWN: self._check_settlement_unknown,
            Status.ESCROWED: self._check_moved,
            Status.RELEASED: self._check_moved,
        }.get(self.status)
        if check:
            check()

    def _check_iff_fields(self) -> None:
        """Check the fields that appear only when the status (or pending reason) calls for them."""
        s = self.status
        if s is not Status.PENDING and (self.pending_reason is not None or self.expires_at is not None):
            raise ValueError("pendingReason and expiresAt appear iff pending (POV §11)")
        if self.action_descriptor is not None and self.pending_reason is not PendingReason.PAYER_ACTION:
            raise ValueError("actionDescriptor appears iff pending payer_action (POV §11)")
        if self.reconcile_by is not None and s is not Status.SETTLEMENT_UNKNOWN:
            raise ValueError("reconcileBy appears iff settlement_unknown (POV §11)")
        if self.error is not None and s not in (Status.FAILED, Status.POLICY_BLOCKED, Status.SETTLEMENT_UNKNOWN):
            raise ValueError("error appears iff failed, policy_blocked or settlement_unknown (POV §11)")

    def _check_settled(self) -> None:
        if self.finality_class is FinalityClass.NONE:
            raise ValueError("settled requires finalityClass != none")
        if self.rail_reference is None:
            raise ValueError("settled requires railReference")
        if self.amount_settled is None:
            raise ValueError("settled requires amountSettled")
        if self.stage is not Stage.SETTLE:
            raise ValueError("settled requires stage settle (POV §4)")

    def _check_moved(self) -> None:
        """Check escrowed and released outcomes: money moved, so like settled they carry the transaction, the amount
        and a finality, at stage settle."""
        name = self.status.value
        if self.finality_class is FinalityClass.NONE:
            raise ValueError(f"{name} requires finalityClass != none")
        if self.rail_reference is None:
            raise ValueError(f"{name} requires railReference")
        if self.amount_settled is None:
            raise ValueError(f"{name} requires amountSettled (the amount that moved)")
        if self.stage is not Stage.SETTLE:
            raise ValueError(f"{name} requires stage settle")

    def _check_failed(self) -> None:
        if self.error is None:
            raise ValueError("failed requires error")
        allowed = ALLOWED_STAGES[self.error.code]
        if self.stage not in allowed:
            raise ValueError(
                f"{self.error.code.value} can't occur at stage {self.stage.value} "
                f"(POV §7 allows {sorted(x.value for x in allowed)})"
            )
        wrong = retry_problem(self.error.code, self.error.retry_action, self.error.retryable)
        if wrong:
            raise ValueError(wrong)

    def _check_policy_blocked(self) -> None:
        if self.stage is not Stage.VALIDATE:
            raise ValueError("policy_blocked requires stage validate")
        if self.finality_class is not FinalityClass.NONE:
            raise ValueError("policy_blocked requires finalityClass none")
        if not self.decision_id:
            raise ValueError("policy_blocked requires decisionId (POV §5, §5.2)")
        if self.error is None or self.error.code is not ErrorCode.POLICY_DENIED:
            raise ValueError("policy_blocked requires error.code policy_denied (POV §5)")
        wrong = retry_problem(self.error.code, self.error.retry_action, self.error.retryable)
        if wrong:
            raise ValueError(wrong)

    def _check_pending(self) -> None:
        if self.pending_reason is None:
            raise ValueError("pending requires pendingReason")
        if self.expires_at is None:
            raise ValueError("pending requires expiresAt")
        if self.pending_reason is PendingReason.PAYER_ACTION and not self.action_descriptor:
            raise ValueError("pending payer_action requires actionDescriptor (POV §5.1)")
        if self.pending_reason is PendingReason.NETWORK and self.finality_class is not FinalityClass.CONDITIONAL:
            raise ValueError("pending network requires finalityClass conditional (POV §5.1)")

    def _check_settlement_unknown(self) -> None:
        if self.stage in (Stage.VALIDATE, Stage.AUTHORIZE):
            raise ValueError("settlement_unknown requires stage submit or later (POV §5, §7.4)")
        if self.error is None or self.error.code not in (ErrorCode.TIMEOUT, ErrorCode.RAIL_UNAVAILABLE):
            raise ValueError("settlement_unknown requires error.code in {timeout, rail_unavailable}")
        if self.error.retry_action is not RetryAction.RECONCILE_FIRST:
            raise ValueError("settlement_unknown requires retryAction reconcile_first")
        if self.error.retryable:
            raise ValueError("settlement_unknown error must be retryable=False")

    @property
    def is_terminal(self) -> bool:
        """Whether the status is final: `settled`, `failed`, `policy_blocked`, `cancelled`, `escrowed` or `released`."""
        return self.status in _TERMINAL

    @classmethod
    def escrowed(cls, rail_reference: str, amount: Money, *, rail_detail: dict | None = None) -> "Outcome":
        """Return the outcome of a deposit into escrow: a payment channel's opening or top-up.

        Final and irreversible. Money that later comes back is a movement of its own (`released()`).

        Args:
            rail_reference: The transaction that moved the deposit.
            amount: The amount deposited.
            rail_detail: The rail's own details, if any.
        """
        return cls(
            status=Status.ESCROWED,
            stage=Stage.SETTLE,
            finality_class=FinalityClass.IRREVERSIBLE,
            rail_reference=rail_reference,
            amount_settled=amount,
            rail_detail=rail_detail,
        )

    @classmethod
    def released(cls, rail_reference: str, amount: Money, *, rail_detail: dict | None = None) -> "Outcome":
        """Return the outcome of money moved back from escrow to the payer: what a channel didn't use, at its close.

        Args:
            rail_reference: The transaction that moved the money back.
            amount: The amount returned.
            rail_detail: The rail's own details, if any.
        """
        return cls(
            status=Status.RELEASED,
            stage=Stage.SETTLE,
            finality_class=FinalityClass.IRREVERSIBLE,
            rail_reference=rail_reference,
            amount_settled=amount,
            rail_detail=rail_detail,
        )

    @classmethod
    def failed(
        cls,
        code: ErrorCode,
        stage: Stage,
        *,
        message: str | None = None,
        rail_detail: dict | None = None,
    ) -> "Outcome":
        """Return a failed outcome, with the retry action the error code's table gives.

        A timeout or `rail_unavailable` at submit or settle becomes `settlement_unknown()` instead, since money may
        have moved.

        Args:
            code: What went wrong.
            stage: The stage it went wrong at.
            message: A message for people, if any.
            rail_detail: The rail's own details, if any.
        """
        if code in (ErrorCode.TIMEOUT, ErrorCode.RAIL_UNAVAILABLE) and stage in (Stage.SUBMIT, Stage.SETTLE):
            return cls.settlement_unknown(
                code,
                stage,
                message=message,
                rail_detail=rail_detail,
            )
        action = DEFAULT_RETRY_ACTION[code]
        return cls(
            status=Status.FAILED,
            stage=stage,
            finality_class=FinalityClass.NONE,
            error=OutcomeError(
                code=code,
                retryable=action in _RETRYABLE_ACTIONS,
                retry_action=action,
                message=message,
            ),
            rail_detail=rail_detail,
        )

    @classmethod
    def settled(
        cls,
        rail_reference: str,
        amount_settled: Money,
        *,
        finality_class: FinalityClass = FinalityClass.IRREVERSIBLE,
        stage: Stage = Stage.SETTLE,
        rail_detail: dict | None = None,
    ) -> "Outcome":
        """Return the outcome of a settled payment.

        Args:
            rail_reference: The rail's reference for the payment, for example a transaction hash.
            amount_settled: The amount that moved.
            finality_class: How final the payment is. Irreversible unless you say.
            stage: The stage it settled at.
            rail_detail: The rail's own details, if any.
        """
        return cls(
            status=Status.SETTLED,
            stage=stage,
            finality_class=finality_class,
            rail_reference=rail_reference,
            amount_settled=amount_settled,
            rail_detail=rail_detail,
        )

    @classmethod
    def policy_blocked(cls, *, decision_id: str | None = None, message: str | None = None) -> "Outcome":
        """Return the outcome of a payment a policy refused: `policy_denied`, at validate, with nothing moved.

        Args:
            decision_id: The id of the decision that refused it. Required by `validate()`.
            message: A message for people, if any.
        """
        return cls(
            status=Status.POLICY_BLOCKED,
            stage=Stage.VALIDATE,
            finality_class=FinalityClass.NONE,
            error=OutcomeError(
                code=ErrorCode.POLICY_DENIED,
                retryable=False,
                retry_action=RetryAction.ESCALATE_HUMAN,
                message=message,
            ),
            decision_id=decision_id,
        )

    @classmethod
    def settlement_unknown(
        cls,
        cause: ErrorCode,
        stage: Stage,
        *,
        reconcile_by: datetime | None = None,
        message: str | None = None,
        rail_detail: dict | None = None,
    ) -> "Outcome":
        """Return the outcome of a payment that may or may not have moved money, so it must be reconciled first.

        Args:
            cause: `ErrorCode.TIMEOUT` or `ErrorCode.RAIL_UNAVAILABLE`.
            stage: Submit or settle.
            reconcile_by: When to ask the rail again. Leave it None: building the receipt sets it from the
                receipt's own `finalAt` plus `RECONCILE_WINDOW`, since this code reads no clock.
            message: A message for people, if any.
            rail_detail: The rail's own details, if any.
        """
        return cls(
            status=Status.SETTLEMENT_UNKNOWN,
            stage=stage,
            finality_class=FinalityClass.NONE,
            error=OutcomeError(
                code=cause,
                retryable=False,
                retry_action=RetryAction.RECONCILE_FIRST,
                message=message,
            ),
            reconcile_by=reconcile_by,
            rail_detail=rail_detail,
        )

    def to_dict(self) -> dict:
        """Return the outcome object as a receipt's `outcome` holds it.

        `railReference`, `amountSettled` and `railDetail` sit at the receipt's top level, so they are left out."""
        d: dict = {
            "status": self.status.value,
            "stage": self.stage.value,
            "finalityClass": self.finality_class.value,
        }
        if self.pending_reason is not None:
            d["pendingReason"] = self.pending_reason.value
        if self.expires_at is not None:
            d["expiresAt"] = rfc3339(self.expires_at)
        if self.action_descriptor is not None:
            d["actionDescriptor"] = self.action_descriptor
        if self.error is not None:
            d["error"] = self.error.to_dict()
        if self.decision_id is not None:
            d["decisionId"] = self.decision_id
        if self.reconcile_by is not None:
            d["reconcileBy"] = rfc3339(self.reconcile_by)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Outcome":
        """Read an outcome object, with `railReference`, `amountSettled` and `railDetail` merged in from the receipt.

        Args:
            d: The outcome object.

        Raises:
            ValueError: The object is invalid, for example `settlement_unknown` without `reconcileBy`.
            KeyError: A required field is missing.
        """
        exp = d.get("expiresAt")
        rb = d.get("reconcileBy")
        if d.get("status") == Status.SETTLEMENT_UNKNOWN.value and not rb:  # on a receipt it's always set (build)
            raise ValueError("settlement_unknown requires reconcileBy")
        return cls(
            status=Status(d["status"]),
            stage=Stage(d["stage"]),
            finality_class=FinalityClass(d["finalityClass"]),
            pending_reason=(PendingReason(d["pendingReason"]) if d.get("pendingReason") else None),
            expires_at=parse_rfc3339(exp) if exp else None,
            action_descriptor=d.get("actionDescriptor"),
            error=OutcomeError.from_dict(d["error"]) if d.get("error") else None,
            decision_id=d.get("decisionId"),
            reconcile_by=parse_rfc3339(rb) if rb else None,
            rail_reference=d.get("railReference"),
            amount_settled=Money.from_dict(d.get("amountSettled")),
            rail_detail=d.get("railDetail"),
        )
