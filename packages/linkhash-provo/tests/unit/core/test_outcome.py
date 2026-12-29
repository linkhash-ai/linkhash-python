import re
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from linkhash.provo.spec.models import Money
from linkhash.provo.spec.outcome import (
    DEFAULT_RETRY_ACTION,
    ErrorCode,
    FinalityClass,
    Outcome,
    OutcomeError,
    PendingReason,
    RetryAction,
    Stage,
    Status,
)


def test_default_retry_action_covers_all_codes():
    assert set(DEFAULT_RETRY_ACTION) == set(ErrorCode)
    assert RetryAction.FIX_REQUEST.value != RetryAction.FIX_CONFIGURATION.value


AT = datetime(2026, 11, 10, 9, 0, tzinfo=UTC)
PAID = Money("1", "USD")
SETTLED, ESCROWED, RELEASED = Outcome.settled("r", PAID), Outcome.escrowed("r", PAID), Outcome.released("r", PAID)
FAILED = Outcome.failed(ErrorCode.VALIDATION_FAILED, Stage.VALIDATE)
BLOCKED = Outcome.policy_blocked(decision_id="dec_1")
UNKNOWN = Outcome.settlement_unknown(ErrorCode.TIMEOUT, Stage.SUBMIT)
PENDING = Outcome(
    status=Status.PENDING,
    stage=Stage.SUBMIT,
    finality_class=FinalityClass.CONDITIONAL,
    pending_reason=PendingReason.NETWORK,
    expires_at=AT,
)


@pytest.mark.parametrize(
    "valid, change, said",
    [
        (SETTLED, {"finality_class": FinalityClass.NONE}, "settled requires finalityClass != none"),
        (SETTLED, {"rail_reference": None}, "settled requires railReference"),
        (SETTLED, {"amount_settled": None}, "settled requires amountSettled"),
        (SETTLED, {"stage": Stage.SUBMIT}, "settled requires stage settle"),
        (ESCROWED, {"finality_class": FinalityClass.NONE}, "escrowed requires finalityClass != none"),
        (ESCROWED, {"amount_settled": None}, "escrowed requires amountSettled"),
        (RELEASED, {"finality_class": FinalityClass.NONE}, "released requires finalityClass != none"),
        (RELEASED, {"amount_settled": None}, "released requires amountSettled"),
        (BLOCKED, {"stage": Stage.AUTHORIZE}, "policy_blocked requires stage validate"),
        (BLOCKED, {"finality_class": FinalityClass.IRREVERSIBLE}, "finalityClass none"),
        (PENDING, {"finality_class": FinalityClass.NONE}, "pending network requires finalityClass conditional"),
        (PENDING, {"pending_reason": PendingReason.PAYER_ACTION}, "payer_action requires actionDescriptor"),
        (FAILED, {"pending_reason": PendingReason.NETWORK}, "pendingReason and expiresAt appear iff pending"),
        (SETTLED, {"expires_at": AT}, "pendingReason and expiresAt appear iff pending"),
        (FAILED, {"reconcile_by": AT}, "reconcileBy appears iff settlement_unknown"),
        (SETTLED, {"reconcile_by": AT}, "reconcileBy appears iff settlement_unknown"),
        # money may have moved: what stops a caller paying again
        (UNKNOWN, {"stage": Stage.VALIDATE}, "settlement_unknown requires stage submit or later"),
        (UNKNOWN, {"stage": Stage.AUTHORIZE}, "settlement_unknown requires stage submit or later"),
        (
            UNKNOWN,
            {"error": OutcomeError(ErrorCode.TIMEOUT, False, RetryAction.RETRY_SAME_KEY)},
            "settlement_unknown requires retryAction reconcile_first",
        ),
        (
            UNKNOWN,
            {"error": OutcomeError(ErrorCode.TIMEOUT, True, RetryAction.RECONCILE_FIRST)},
            "settlement_unknown error must be retryable=False",
        ),
    ],
)
def test_an_outcome_with_one_field_that_doesn_t_fit_its_status_is_refused(valid, change, said):
    """Each starts from an outcome that is allowed and changes one field, so only the rule named can refuse it."""
    with pytest.raises(ValueError, match=re.escape(said)):
        replace(valid, **change)


def test_failed_requires_error():
    with pytest.raises(ValueError):
        Outcome(status=Status.FAILED, stage=Stage.VALIDATE, finality_class=FinalityClass.NONE)


def test_policy_blocked_invariants():
    with pytest.raises(ValueError):  # POV §5.2: no decisionId is a bug
        Outcome.policy_blocked()
    o = Outcome.policy_blocked(decision_id="dec_1")
    assert o.error is not None
    assert o.error.code is ErrorCode.POLICY_DENIED
    assert o.error.retry_action is RetryAction.ESCALATE_HUMAN


def test_pending_requires_reason_and_expiry():
    with pytest.raises(ValueError):
        Outcome(
            status=Status.PENDING,
            stage=Stage.SUBMIT,
            finality_class=FinalityClass.CONDITIONAL,
            pending_reason=PendingReason.NETWORK,
        )
    Outcome(
        status=Status.PENDING,
        stage=Stage.SUBMIT,
        finality_class=FinalityClass.CONDITIONAL,
        pending_reason=PendingReason.NETWORK,
        expires_at=datetime.now(UTC),
    )


def test_settlement_unknown_invariants():
    with pytest.raises(ValueError):
        Outcome.settlement_unknown(ErrorCode.VALIDATION_FAILED, Stage.SUBMIT, reconcile_by=datetime.now(UTC))
    with pytest.raises(ValueError, match="requires error.code in"):
        Outcome(
            status=Status.SETTLEMENT_UNKNOWN,
            stage=Stage.SUBMIT,
            finality_class=FinalityClass.NONE,
            error=OutcomeError(ErrorCode.VALIDATION_FAILED, False, RetryAction.RECONCILE_FIRST),
        )
    # no reconcileBy yet: its receipt sets it, from its own finalAt (core reads no clock); read back, it's required
    o = Outcome(
        status=Status.SETTLEMENT_UNKNOWN,
        stage=Stage.SUBMIT,
        finality_class=FinalityClass.NONE,
        error=OutcomeError(ErrorCode.TIMEOUT, False, RetryAction.RECONCILE_FIRST),
    )
    assert "reconcileBy" not in o.to_dict()
    with pytest.raises(ValueError, match="requires reconcileBy"):
        Outcome.from_dict(o.to_dict())


def test_failed_timeout_at_submit_becomes_unknown():
    o = Outcome.failed(ErrorCode.TIMEOUT, Stage.SUBMIT)
    assert o.status is Status.SETTLEMENT_UNKNOWN
    assert o.error is not None
    assert o.error.retry_action is RetryAction.RECONCILE_FIRST
    assert o.error.retryable is False
    assert o.reconcile_by is None  # its receipt sets it (receipt.build, from finalAt)
    assert not o.is_terminal


def test_failed_before_submit_stays_failed():
    o = Outcome.failed(ErrorCode.TIMEOUT, Stage.VALIDATE)
    assert o.status is Status.FAILED
    assert o.error is not None
    assert o.error.retryable is True
    assert o.is_terminal


def test_dict_roundtrip():
    o = Outcome.settled("0xabc", Money("0.08", "USDC"), rail_detail={"rail": "x402"})
    d = o.to_dict()
    # PRF hoists these out of the outcome object
    assert "railReference" not in d
    assert "amountSettled" not in d
    assert "railDetail" not in d
    merged = dict(d)
    merged["railReference"] = "0xabc"
    merged["amountSettled"] = {"amount": "0.08", "currency": "USDC"}
    merged["railDetail"] = {"rail": "x402"}
    o2 = Outcome.from_dict(merged)
    assert o2.status is Status.SETTLED
    assert o2.rail_reference == "0xabc"
    assert o2.amount_settled is not None
    assert o2.amount_settled.amount == "0.08"
    assert o2.rail_detail == {"rail": "x402"}


# ---- `error` on exactly failed, policy_blocked (policy_denied) and settlement_unknown


def _err(code, action, retryable=False):
    from linkhash.provo.spec.outcome import OutcomeError

    return OutcomeError(code=code, retryable=retryable, retry_action=action)


def test_policy_blocked_carries_policy_denied():
    with pytest.raises(ValueError, match="policy_denied"):
        Outcome(
            status=Status.POLICY_BLOCKED, stage=Stage.VALIDATE, finality_class=FinalityClass.NONE, decision_id="dec_1"
        )
    with pytest.raises(ValueError, match="policy_denied"):
        Outcome(
            status=Status.POLICY_BLOCKED,
            stage=Stage.VALIDATE,
            finality_class=FinalityClass.NONE,
            decision_id="dec_1",
            error=_err(ErrorCode.VALIDATION_FAILED, RetryAction.FIX_REQUEST),
        )
    o = Outcome.policy_blocked(decision_id="dec_1")
    assert o.error is not None
    assert o.error.code is ErrorCode.POLICY_DENIED


@pytest.mark.parametrize(
    "make",
    [
        lambda e: Outcome(
            status=Status.SETTLED,
            stage=Stage.SETTLE,
            finality_class=FinalityClass.IRREVERSIBLE,
            rail_reference="0x1",
            amount_settled=__import__("linkhash.provo", fromlist=["Money"]).Money("1", "USDC"),
            error=e,
        ),
        lambda e: Outcome(status=Status.CANCELLED, stage=Stage.VALIDATE, finality_class=FinalityClass.NONE, error=e),
        lambda e: Outcome(
            status=Status.PENDING,
            stage=Stage.SUBMIT,
            finality_class=FinalityClass.CONDITIONAL,
            pending_reason=PendingReason.NETWORK,
            expires_at=__import__("datetime").datetime.now(),
            error=e,
        ),
    ],
    ids=["settled", "cancelled", "pending"],
)
def test_no_error_on_other_statuses(make):
    with pytest.raises(ValueError, match="error"):
        make(_err(ErrorCode.TIMEOUT, RetryAction.RETRY_SAME_KEY, True))


# ---- stages: where POV contradicts itself, and credential_expired ----------------------------------


def test_price_exceeded_at_validate_or_authorize():
    for stage in (Stage.VALIDATE, Stage.AUTHORIZE):
        assert Outcome.failed(ErrorCode.PRICE_EXCEEDED, stage).stage is stage
    with pytest.raises(ValueError):
        Outcome.failed(ErrorCode.PRICE_EXCEEDED, Stage.SETTLE)


def test_failed_at_settle_when_the_rail_says_nothing_moved():
    """x402 /settle success:false before broadcast; a reverted transaction."""
    for code in (ErrorCode.COUNTERPARTY_REJECTED, ErrorCode.INSUFFICIENT_FUNDS):
        o = Outcome.failed(code, Stage.SETTLE)
        assert o.status is Status.FAILED and o.stage is Stage.SETTLE
    with pytest.raises(ValueError):  # POV §7.1: validate or authorize only
        Outcome.failed(ErrorCode.CREDENTIAL_EXPIRED, Stage.SETTLE)


def test_credential_expired_is_not_allowed_at_submit():
    with pytest.raises(ValueError):
        Outcome.failed(ErrorCode.CREDENTIAL_EXPIRED, Stage.SUBMIT)
