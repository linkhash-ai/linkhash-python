"""PRF §3.1's completeness inside a receipt's objects: every key PRF gives agent, intent, offer, attempt,
outcome, timestamps and each amount is there, null when unknown. A key PRF doesn't name is allowed."""

import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from linkhash.core import canonicalize
from support.receipts import whole

from linkhash.provo import SCHEMA_VERSION, LocalSigner, seal, verify

KEY = LocalSigner(bytes(range(32)))
# PRF §3 and §3.1, written out here: read from the library, a key it forgot would be missing from the test too.
MONEY = ("amount", "currency")
KEYS = {
    "": (
        *("schemaVersion", "receiptId", "idempotencyKey", "agent", "principal", "intent", "offer", "verdict"),
        *("attempt", "outcome", "amountSettled", "railReference", "amountReported", "anomalies", "railDetail"),
        *("timestamps", "latencyMs"),  # and what sealing adds: prevReceiptHash, receiptHash, signature
    ),
    "agent": ("name", "keyFingerprint", "signer"),
    "intent": ("to", "maxMoney", "purposeHash", "mandateRef", "mandate"),
    "offer": ("amount", "rail", "offerRef", "expires", "network", "payTo"),
    "attempt": ("attemptNo", "rail"),
    "outcome": ("status", "stage", "finalityClass"),
    "timestamps": ("createdAt", "policyAt", "railSubmittedAt", "finalAt"),
    "intent.maxMoney": MONEY,
    "offer.amount": MONEY,
    "amountSettled": MONEY,
    "amountReported": MONEY,
}
EVERY_KEY = [f"{outer}.{key}".lstrip(".") for outer, keys in KEYS.items() for key in keys]
# What is refused before a receipt's fields are read: without its key's name, or its id.
REFUSED_FIRST = {
    "agent": "no public key given for None",
    "agent.keyFingerprint": "no public key given for None",
    "receiptId": "receiptId must be a string",
}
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
            "amountReported": {"amount": "0.01", "currency": "USDC"},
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


@pytest.mark.parametrize("missing", EVERY_KEY)
def test_a_receipt_missing_any_key_fails_verify_naming_it(missing):
    """Catches a key PRF gives a receipt, at the top or inside its objects and amounts, that can be left out unseen
    (PRF §3.1: absence is a schema violation)."""
    body = receipt()
    *outer, key = missing.split(".")
    holder = body
    for name in outer:
        holder = holder[name]
    holder.pop(key, None)
    found = checked(body)
    assert not found.ok
    said = str(found.error)
    assert REFUSED_FIRST.get(missing, f"malformed receipt: no {missing} (PRF §3") in said, said


@pytest.mark.parametrize("name", ["intent", "intent__to", "attempt", "outcome", "timestamps"])
def test_an_object_that_is_null_fails_verify(name):
    """intent, intent.to, attempt, outcome and timestamps are objects (only offer, verdict and amounts may be null). An
    agent that is null names no key, which the verifier refuses before it reads the fields."""
    found = checked(receipt(**{name: None}))
    assert not found.ok and f"{name.replace('__', '.')} must be an object" in str(found.error)


def test_a_null_offer_and_a_key_prf_does_not_name_are_allowed():
    assert checked(receipt(offer=None, intent__note="mine", extra="kept")).ok


@pytest.mark.parametrize("number", [0, -1, "1", True, None])
def test_an_attempt_that_isn_t_numbered_from_1_fails_verify(number):
    found = checked(receipt(attempt__attemptNo=number))
    assert not found.ok and "attempt.attemptNo" in str(found.error)
    assert checked(receipt(attempt__attemptNo=2)).ok


@pytest.mark.parametrize("principal", ["Ann Lee", "", "a" * 201, "org:\u0007", 7])
def test_a_principal_that_isn_t_a_short_id_fails_verify(principal):
    """What the library never writes: a name, a page of text, or no text at all. Catches one shown by a verifier as who
    the agent acts for."""
    found = checked(receipt(principal=principal))
    assert not found.ok and "principal" in str(found.error)
    assert checked(receipt(principal=None)).ok and checked(receipt(principal="org:acme")).ok


def test_a_receipt_over_the_size_limit_fails_verify():
    """PRF's 64 KiB, of the receipt as signed: up to it, it verifies, whatever others added beside it since."""

    def of(size: int) -> dict:
        empty = seal(receipt(railDetail={"note": ""}), None, KEY)
        room = size - len(canonicalize(empty))
        return seal(receipt(railDetail={"note": "x" * room}), None, KEY)

    keys = [KEY.public_key()]
    assert verify([of(64 * 1024)], keys).ok
    assert verify([{**of(64 * 1024), "countersignatures": [{"type": "mine"}]}], keys).ok
    found = verify([of(64 * 1024 + 1)], keys)
    assert not found.ok and "64 KiB" in str(found.error)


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


@pytest.mark.parametrize("where", ["intent__maxMoney", "offer__amount", "amountSettled", "amountReported"])
@pytest.mark.parametrize("amount", ["1_000", "1e3", "+1", " 1", "-5", "1.", "abc", "", 1])
def test_an_amount_is_a_strict_decimal_string(where, amount):
    """PRF §3.1, Money, whatever the outcome. Catches an amount another reader would take for a different one."""
    for outcome in ({"status": "settled"}, {"status": "failed"}):
        change = {where: {"amount": amount, "currency": "USDC"}}
        if where == "amountSettled" and outcome["status"] == "failed":
            continue  # POV allows none
        report = checked(receipt(outcome=whole({"outcome": outcome})["outcome"], **change))
        assert not report.ok and where.replace("__", ".") in str(report.error), report.error
