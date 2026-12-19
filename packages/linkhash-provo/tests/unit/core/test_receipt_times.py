"""A receipt's times (PRF §3.1): each an RFC 3339 time with its offset, or null; and a payment handed to its rail
(stage submit or settle) says when, in railSubmittedAt. A decision token's expiry is checked against that time
(§3.8), so a settled receipt that leaves it out would pass with a token long expired."""

import copy
from datetime import UTC, datetime

import pytest
from linkhash.core.times import rfc3339
from support.receipts import whole

from linkhash.provo import LocalSigner, seal, verify
from linkhash.provo.spec.tokens import issue
from linkhash.provo.spec.verdicts import combine, decision

SIGNER = LocalSigner(bytes(range(32)))
NOW = 1_800_000_000
OFFER = {
    "amount": {"amount": "0.08", "currency": "USDC"},
    "rail": "x402",
    "offerRef": "req_1",
    "expires": None,
    "network": "eip155:84532",
    "payTo": "0x1111111111111111111111111111111111111111",
}
INTENT = {"to": {"url": "https://api.example.com/data"}, "maxMoney": {"amount": "0.08", "currency": "USDC"}}


def receipt(status: str, timestamps: dict, *, token_issued: int = NOW, outcome: dict | None = None) -> dict:
    """A receipt whose local decision's token was issued at token_issued, with these times and outcome."""
    d = decision("allow", decision_id="dec_1", policy_id="trip", policy_version=1)
    body = whole(
        {
            "receiptId": "rcpt_1",
            "idempotencyKey": "pay-1",
            "agent": {"name": "a", "keyFingerprint": SIGNER.fingerprint},
            "intent": copy.deepcopy(INTENT),
            "offer": copy.deepcopy(OFFER),
            "verdict": combine([d]),
            "outcome": {"status": status, **(outcome or {})},
            "timestamps": {"createdAt": "2027-01-15T08:00:00.000Z", **timestamps},
        }
    )
    body["verdict"]["decisions"][0]["decisionToken"] = issue(
        SIGNER,
        decision_id="dec_1",
        policy_id="trip",
        policy_version=1,
        intent=body["intent"],
        offer=OFFER,
        now=token_issued,
    )
    return seal(body, None, SIGNER)


def checked(r: dict, schema: bool = True):
    return verify([r], [SIGNER.public_key()], schema=schema)


@pytest.mark.parametrize("status", ["settled", "settlement_unknown"])
def test_a_payment_handed_to_its_rail_says_when(status):
    """Catches a settled (or unknown) receipt with railSubmittedAt null passing, its token's expiry unchecked: here a
    token that expired a month before."""
    month_old = NOW - 30 * 24 * 3600
    found = checked(receipt(status, {"railSubmittedAt": None}, token_issued=month_old))
    assert not found.ok and "says when (timestamps.railSubmittedAt)" in str(found.error)
    alone = checked(receipt(status, {"railSubmittedAt": None}, token_issued=month_old), schema=False)
    assert not alone.ok and "decision token's expiry is checked against it" in str(alone.error)  # the token check too
    late = checked(receipt(status, {"railSubmittedAt": rfc3339_at(NOW)}, token_issued=month_old))
    assert not late.ok and "after its decision token expired" in str(late.error)
    assert checked(receipt(status, {"railSubmittedAt": rfc3339_at(NOW + 1)})).ok


def test_a_payment_never_handed_over_has_no_submission_time():
    """A failure before the rail (stage validate) submitted nothing: null is right, and there is no expiry to check."""
    assert checked(receipt("failed", {"railSubmittedAt": None}, token_issued=NOW - 30 * 24 * 3600)).ok


@pytest.mark.parametrize(
    ("name", "said"),
    [
        ("createdAt", "2027-01-15T08:00:00"),  # no offset: read in the checker's own zone, so refused
        ("finalAt", "2027-01-15"),
        ("railSubmittedAt", "20270115T080001Z"),
        ("policyAt", "yesterday"),
        ("createdAt", "0001-01-01T00:00:00+01:00"),  # in year 0 in UTC: an OverflowError, not a ValueError, before
        ("railSubmittedAt", "9999-12-31T23:59:59-01:00"),  # in year 10000 in UTC
    ],
)
def test_a_time_that_isn_t_rfc_3339_with_its_offset_is_a_malformed_receipt_not_a_crash(name, said):
    found = checked(receipt("settled", {"railSubmittedAt": "2027-01-15T08:00:01.000Z", name: said}))
    assert not found.ok and f"timestamps.{name} is an RFC 3339 time" in str(found.error)
    # without the schema, only railSubmittedAt and policyAt are read, against the decision token's times: refused,
    # never raised
    alone = checked(receipt("settled", {"railSubmittedAt": "2027-01-15T08:00:01.000Z", name: said}), schema=False)
    read = {"railSubmittedAt": (False, "unreadable railSubmittedAt"), "policyAt": (False, "unreadable policyAt")}
    assert (alone.ok, alone.error) == read.get(name, (True, None))


def rfc3339_at(seconds: int) -> str:
    return rfc3339(datetime.fromtimestamp(seconds, UTC))
