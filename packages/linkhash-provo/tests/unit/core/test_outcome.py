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


def test_settled_requires_fields():
    with pytest.raises(ValueError):
        Outcome(
            status=Status.SETTLED,
            stage=Stage.SETTLE,
            finality_class=FinalityClass.NONE,
            rail_reference="r",
            amount_settled=Money("1", "USD"),
        )
    with pytest.raises(ValueError):
        Outcome(
            status=Status.SETTLED,
            stage=Stage.SETTLE,
            finality_class=FinalityClass.IRREVERSIBLE,
            amount_settled=Money("1", "USD"),
        )
    with pytest.raises(ValueError):
        Outcome(
            status=Status.SETTLED, stage=Stage.SETTLE, finality_class=FinalityClass.IRREVERSIBLE, rail_reference="r"
        )


def test_failed_requires_error():
    with pytest.raises(ValueError):
        Outcome(status=Status.FAILED, stage=Stage.VALIDATE, finality_class=FinalityClass.NONE)


def test_policy_blocked_invariants():
    with pytest.raises(ValueError):
        Outcome(status=Status.POLICY_BLOCKED, stage=Stage.AUTHORIZE, finality_class=FinalityClass.NONE)
    with pytest.raises(ValueError):
        Outcome(status=Status.POLICY_BLOCKED, stage=Stage.VALIDATE, finality_class=FinalityClass.IRREVERSIBLE)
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
