"""Every failed outcome's retryAction and retryable are its code's, by POV §7's table (spec/error_codes.py), which the
builder writes and the verifier checks: a receipt saying otherwise fails verify, naming the code and its action."""

import pytest
from support.receipts import whole

from linkhash.provo import LocalSigner, seal, verify
from linkhash.provo.spec.error_codes import CODES, ErrorCode, RetryAction
from linkhash.provo.spec.outcome import Outcome, Stage

SIGNER = LocalSigner(bytes(range(32)))


def failed(code: str, action: str, retryable: bool, stage: str = "validate"):
    error = {"code": code, "retryable": retryable, "retryAction": action}
    body = whole(
        {
            "receiptId": "rcpt_1",
            "agent": {"name": "a", "keyFingerprint": SIGNER.fingerprint},
            "outcome": {"status": "failed", "stage": stage, "finalityClass": "none", "error": error},
            "timestamps": {"createdAt": "2027-01-15T08:00:00.000Z"},
        }
    )
    return verify([seal(body, None, SIGNER)], [SIGNER.public_key()])


@pytest.mark.parametrize(
    "code, action, retryable, stage, why",
    [
        ("validation_failed", "retry_same_key", True, "validate", "validation_failed's retryAction is fix_request"),
        ("insufficient_funds", "retry_later", True, "authorize", "insufficient_funds's retryAction is escalate_human"),
        ("rail_unavailable", "retry_same_key", False, "validate", "rail_unavailable is retryable: true"),
        ("price_exceeded", "raise_ceiling_or_abort", True, "authorize", "price_exceeded is retryable: false"),
    ],
)
def test_a_failed_receipt_whose_retry_isn_t_its_code_s_fails_verify(code, action, retryable, stage, why):
    """Catches the check made only for settlement_unknown, or the table misread."""
    report = failed(code, action, retryable, stage)
    assert not report.ok and why in str(report.error), report.error
    assert str(report.error).startswith("an outcome POV doesn't allow")


def test_each_code_s_own_retry_verifies_and_the_builder_writes_it():
    """For every code: what Outcome.failed writes is the table's, and a receipt saying so verifies."""
    for code, row in CODES.items():
        if code in (ErrorCode.TIMEOUT, ErrorCode.RAIL_UNAVAILABLE):
            stage = Stage.VALIDATE
        else:
            stage = Stage(sorted(row.stages)[0])
        o = Outcome.failed(code, stage)
        assert o.error is not None and (o.error.retry_action, o.error.retryable) == (row.action, row.retryable)
        assert failed(code.value, row.action.value, row.retryable, stage.value).ok, code
    assert CODES[ErrorCode.LIMIT_EXCEEDED].action is RetryAction.RETRY_AFTER_WINDOW
