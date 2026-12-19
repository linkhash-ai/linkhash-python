"""PRF §3.1's completeness inside a receipt's objects: every key PRF gives agent, intent, offer, attempt,
outcome, timestamps and each amount is there, null when unknown. A key PRF doesn't name is allowed."""

import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from support.receipts import whole

from linkhash.provo import SCHEMA_VERSION, LocalSigner, seal, verify

KEY = LocalSigner(bytes(range(32)))
PUBLISHED = Path(__file__).parents[5] / "examples" / "published"


def receipt(**change) -> dict:
    """A whole receipt body, settled, with an offer and amounts, changed as given (a key set to ... is
    removed, as "outer.key")."""
    body = whole(
        {
            "receiptId": "rcpt_1",
            "idempotencyKey": "k1",
            "agent": {"name": "a", "keyFingerprint": KEY.fingerprint, "signer": "local"},
            "intent": {"to": {"url": "https://x.example"}, "maxMoney": {"amount": "1", "currency": "USDC"}},
            "offer": {"amount": {"amount": "1", "currency": "USDC"}, "rail": "x402"},
            "attempt": {"attemptNo": 1, "rail": "x402"},
            "outcome": {"status": "settled"},
        }
    )
    for where, value in change.items():
        outer, _, key = where.partition("__")
        holder = body[outer] if key else body
        if value is ...:
            holder.pop(key or outer)
        else:
            holder[key or outer] = value
    return body


def checked(body: dict):
    return verify([seal(body, None, KEY)], [KEY.public_key()])


def test_the_library_writes_prf_1_0():
    assert SCHEMA_VERSION == "prf/1.0"


def test_a_whole_receipt_verifies():
    assert checked(receipt()).ok


@pytest.mark.parametrize(
    "where, said",
    [
        ("agent__signer", "no agent.signer"),
        ("intent__purposeHash", "no intent.purposeHash"),
        ("intent__mandate", "no intent.mandate"),
        ("offer__payTo", "no offer.payTo"),
        ("attempt__attemptNo", "no attempt.attemptNo"),
        ("timestamps__policyAt", "no timestamps.policyAt"),
        ("outcome__finalityClass", "no outcome.finalityClass"),
    ],
)
def test_a_receipt_missing_a_nested_key_fails_verify_naming_it(where, said):
    """Catches completeness checked at the top level only (PRF §3.1: absence is a schema violation)."""
    found = checked(receipt(**{where: ...}))
    assert not found.ok and said in str(found.error) and "PRF §3.1" in str(found.error)


def test_an_amount_missing_its_currency_fails_verify():
    found = checked(receipt(amountSettled={"amount": "1"}))
    assert not found.ok and "no amountSettled.currency" in str(found.error)


@pytest.mark.parametrize("name", ["intent", "attempt", "timestamps"])
def test_an_object_that_is_null_fails_verify(name):
    """intent, attempt and timestamps are objects (only offer, verdict and amounts may be null). An agent that is null
    names no key, which the verifier refuses before it reads the fields."""
    found = checked(receipt(**{name: None}))
    assert not found.ok and f"{name} must be an object" in str(found.error)


def test_a_null_offer_and_a_key_prf_does_not_name_are_allowed():
    assert checked(receipt(offer=None, intent__note="mine", extra="kept")).ok


def test_another_schema_version_is_refused():
    """prf/1.0 is the one version: a receipt that names another isn't read."""
    found = checked(receipt(schemaVersion="prf/1.1"))
    assert not found.ok and "unknown schemaVersion" in (found.error or "")


def test_the_published_chain_still_verifies():
    """The example chain in examples/published verifies, every key of its receipts' objects there."""
    receipts = [json.loads(line) for line in (PUBLISHED / "receipts.jsonl").read_text().splitlines() if line]
    assert receipts and {r["schemaVersion"] for r in receipts} == {"prf/1.0"}
    key = load_pem_public_key((PUBLISHED / "agent.pub").read_bytes())
    assert isinstance(key, Ed25519PublicKey)
    found = verify(receipts, [key])
    assert found.ok and found.count == len(receipts), found.error
