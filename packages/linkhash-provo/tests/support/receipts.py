"""A hand-built receipt body made whole, as the library builds one: every PRF §3 field and every key of its objects
(null when unknown, as the test doesn't say), and an outcome POV allows for its status (verify checks both). Tests
that build receipts by hand write only what they test."""

from linkhash.provo.spec._timestamps import SUBMITTED_STAGES
from linkhash.provo.spec.completeness import OBJECTS, OR_NULL
from linkhash.provo.spec.receipt import FIELDS, SCHEMA_VERSION

SUBMITTED_AT = "2026-11-02T10:00:00.000Z"  # when a payment the test hands to its rail was handed over, unless it says

OUTCOMES = {  # the least POV asks of each status (§5, §7)
    "settled": {"stage": "settle", "finalityClass": "irreversible"},
    "failed": {
        "stage": "validate",
        "finalityClass": "none",
        "error": {"code": "validation_failed", "retryable": False, "retryAction": "fix_request"},
    },
    "policy_blocked": {"stage": "validate", "finalityClass": "none", "decisionId": "dec_1"},
    "settlement_unknown": {
        "stage": "submit",
        "finalityClass": "none",
        "error": {"code": "rail_unavailable", "retryable": False, "retryAction": "reconcile_first"},
        "reconcileBy": "2026-11-02T11:00:00.000Z",
    },
    "pending": {
        "stage": "authorize",
        "finalityClass": "none",
        "pendingReason": "counterparty",
        "expiresAt": "2026-11-02T11:00:00.000Z",
    },
}


def whole(body: dict) -> dict:
    """body with every field PRF gives a receipt, and its outcome completed for its status (what body gives wins).
    A settled one gets a rail reference and an amount, which POV says it must carry; one handed to its rail (stage
    submit or settle) gets railSubmittedAt, its createdAt unless the body gives timestamps.railSubmittedAt."""
    out: dict = {k: None for k in FIELDS if k not in ("prevReceiptHash", "receiptHash", "signature")}
    out["schemaVersion"] = SCHEMA_VERSION
    out["idempotencyKey"] = "k-1"  # every payment has one (PRF §3): the body's, when it gives one (None included)
    out.update(body)
    outcome = dict(out.get("outcome") or {})
    status = outcome.get("status", "failed")
    out["outcome"] = {"status": status, **OUTCOMES.get(status, {}), **outcome}
    if status == "settled":
        out["railReference"] = out["railReference"] or "0xabc"
        out["amountSettled"] = out["amountSettled"] or {"amount": "0.01", "currency": "USDC"}
    for name, keys in OBJECTS.items():  # each object with every key, what body gives winning
        given = out.get(name)
        out[name] = {**dict.fromkeys(keys), **(given if isinstance(given, dict) else {})}
    for name, keys in OR_NULL.items():
        if isinstance(out.get(name), dict):
            out[name] = {**dict.fromkeys(keys), **out[name]}
    if "attemptNo" not in (body.get("attempt") or {}):  # which try it was, from 1: never null
        out["attempt"]["attemptNo"] = 1
    if out["intent"]["to"] is None:
        out["intent"]["to"] = {"url": None}
    given_times = body.get("timestamps")
    given_times = given_times if isinstance(given_times, dict) else {}
    if out["outcome"]["stage"] in SUBMITTED_STAGES and "railSubmittedAt" not in given_times:
        # handed to the rail: it says when (PRF §3.1), as the library's receipts do
        out["timestamps"]["railSubmittedAt"] = out["timestamps"]["createdAt"] or SUBMITTED_AT
    return out
