"""The core's refusals, each with its exact words: a vault's countersignature beside an anchor that isn't one, isn't of
an anchor, or disagrees with it; a countersignature that isn't a vault's, or is over something else; an anchor whose
window, root or hashes are malformed; a passkey assertion for another text, too short, or under a key it can't be;
a signer that returns no signature, or one that doesn't verify, whether asked at once or awaited; and the errors'
kinds and codes."""

import asyncio
import hashlib
import json

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from support.authenticator import Authenticator

from linkhash.core import LocalSigner, anchor, assertion_text, canonicalize, check_anchors, seal, sha256_hex_prefixed
from linkhash.core.anchor_witnesses import problem as anchor_problem
from linkhash.core.anchors import anchor_hash
from linkhash.core.errors import EngineUnavailable, IntegrationError, LinkHashError, PolicyServiceError
from linkhash.core.signing import (
    InvalidRecordSignature,
    achecked_signature,
    checked_signature,
    fingerprint_of,
)
from linkhash.core.vault import check_countersignature
from linkhash.core.webauthn import b64url, verify_assertion

KEY = LocalSigner(bytes(range(32)))
VAULT = Ed25519PrivateKey.generate()
VAULT_HEX = VAULT.public_key().public_bytes_raw().hex()


def by_the_vault(**statement) -> dict:
    statement = {"v": "vault-countersignature/1", "by": "vault-1", **statement}
    statement["keyFingerprint"] = fingerprint_of(VAULT.public_key())
    signature = VAULT.sign(sha256_hex_prefixed(canonicalize(statement)).encode())
    return {"statement": statement, "signature": "ed25519:" + signature.hex()}


def an_anchor() -> dict:
    records, prev = [], None
    for i in range(2):
        records.append(seal({"receiptId": f"r{i}", "n": i}, prev, KEY))
        prev = records[-1]["receiptHash"]
    return anchor(records, KEY)


def witnessed_by(a: dict, **said) -> dict:
    """The anchor, with the vault's countersignature of it beside, saying what `said` overrides."""
    statement = {"type": "vault.anchored", "anchorHash": a["anchorHash"], "anchorId": a["anchorId"], "root": a["root"]}
    return {**a, "countersignatures": [by_the_vault(**{**statement, "prevAnchorRoot": a["prevAnchorRoot"], **said})]}


# ---- a vault's countersignatures beside an anchor ------------------------------------------------------------------


def test_an_anchor_its_vault_witnessed_holds():
    a = an_anchor()
    assert anchor_problem(a, [VAULT_HEX]) is None  # none beside it: nothing to check
    assert anchor_problem(witnessed_by(a), [VAULT_HEX]) is None
    assert (
        anchor_problem({**a, "countersignatures": [{"type": "vault.anchored", "mismatch": "x"}]}, [VAULT_HEX]) is None
    )


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"countersignatures": {"statement": {}}}, "malformed anchor: countersignatures is a list"),
        ({"countersignatures": "x"}, "malformed anchor: countersignatures is a list"),
    ],
)
def test_countersignatures_beside_an_anchor_are_a_list(change, said):
    assert anchor_problem({**an_anchor(), **change}, [VAULT_HEX]) == said


def test_a_countersignature_beside_an_anchor_is_of_an_anchor():
    """Catches a vault's settled countersignature on a receipt, carried beside an anchor, read as witnessing it."""
    a = an_anchor()
    settled = {**a, "countersignatures": [by_the_vault(type="vault.settled", receiptHash="sha256:" + "ab" * 32)]}
    assert anchor_problem(settled, [VAULT_HEX]) == (
        "a countersignature beside the anchor isn't of an anchor (vault.anchored)"
    )


@pytest.mark.parametrize("name", ["anchorId", "root", "prevAnchorRoot"])
def test_a_countersignature_beside_an_anchor_agrees_with_it(name):
    """The countersignature is over the anchor's hash, and what else it names must be the anchor's too. Catches a
    statement that says the vault saw another anchor, root, or anchor before it."""
    witnessed = witnessed_by(an_anchor(), **{name: "something else"})
    assert anchor_problem(witnessed, [VAULT_HEX]) == f"a countersignature beside the anchor names another {name}"


# ---- a vault's countersignature, checked over what it is on --------------------------------------------------------


@pytest.mark.parametrize("found", [None, "x", {}, {"statement": "x"}, {"signature": "ed25519:00"}])
def test_what_isn_t_a_countersignature_is_said_so(found):
    assert check_countersignature(found, VAULT_HEX) == "not a countersignature"


@pytest.mark.parametrize(
    "statement",
    [
        {"type": "vault.settled"},  # no version
        {"v": "vault-countersignature/2", "type": "vault.settled"},
        {"v": "vault-countersignature/1", "type": "vault.paid"},
    ],
)
def test_a_statement_of_another_version_or_type_isn_t_a_vault_s(statement):
    assert check_countersignature({"statement": statement, "signature": "x"}, VAULT_HEX) == (
        "not a vault's countersignature"
    )


@pytest.mark.parametrize(
    ("over", "name"),
    [
        ({"receipt_hash": "sha256:" + "cd" * 32}, "receiptHash"),
        ({"decision_id": "dec_2"}, "decisionId"),
        ({"action_hash": "sha256:" + "ef" * 32}, "actionHash"),
        ({"anchor_hash": "sha256:" + "01" * 32}, "anchorHash"),
    ],
)
def test_a_countersignature_is_over_what_it_is_found_on(over, name):
    """Catches a countersignature checked for its signature alone, and so moved from what it is over to another."""
    found = by_the_vault(
        type="vault.approved",
        receiptHash="sha256:" + "ab" * 32,
        decisionId="dec_1",
        actionHash="sha256:" + "ab" * 32,
        anchorHash="sha256:" + "ab" * 32,
    )
    assert check_countersignature(found, VAULT_HEX) is None
    assert check_countersignature(found, VAULT_HEX, **over) == f"it is for another {name}"


@pytest.mark.parametrize("kind", ["vault.settled", "vault.anchored"])
def test_a_countersignature_is_of_the_type_where_it_is_found(kind):
    """Catches a statement of one type taken where another belongs, over the same ids."""
    found = by_the_vault(type="vault.approved", decisionId="dec_1", receiptHash="sha256:" + "ab" * 32)
    assert check_countersignature(found, VAULT_HEX, kind="vault.approved", decision_id="dec_1") is None
    assert check_countersignature(found, VAULT_HEX, kind=kind, decision_id="dec_1") == (
        f"it is a vault.approved countersignature where a {kind} one belongs"
    )


# ---- an anchor's own form ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"window": {"fromReceipt": "r0", "toReceipt": "r1", "count": 0}}, "its window names its first and last"),
        ({"window": {"fromReceipt": "r0", "toReceipt": "r1", "count": True}}, "its window names its first and last"),
        ({"window": {"fromReceipt": "r0", "toReceipt": 1, "count": 2}}, "its window names its first and last"),
        ({"root": None}, "root and prevAnchorRoot are hashes"),
        ({"prevAnchorRoot": 7}, "root and prevAnchorRoot are hashes"),
        ({"note": 1.5}, "the anchor can't be canonicalized"),
    ],
)
def test_an_anchor_whose_form_is_wrong_is_refused_with_why(change, said):
    a = an_anchor()
    found = check_anchors([], [{**a, **change}], [KEY.public_key()])
    assert not found.ok and found.error is not None and said in found.error, found.error


def resigned(a: dict, **change) -> dict:
    """The anchor changed, its hash and signature made again: what whoever holds the key could write."""
    doc = {k: v for k, v in {**a, **change}.items() if k not in ("anchorHash", "signature")}
    doc["anchorHash"] = anchor_hash(doc)
    doc["signature"] = checked_signature(KEY, doc["anchorHash"].encode("utf-8"))
    return doc


def test_an_anchor_whose_window_ends_elsewhere_is_refused():
    records, prev = [], None
    for i in range(2):
        records.append(seal({"receiptId": f"r{i}", "n": i}, prev, KEY))
        prev = records[-1]["receiptHash"]
    a = anchor(records, KEY)
    elsewhere = resigned(a, window={**a["window"], "toReceipt": "r9"})
    found = check_anchors(records, [elsewhere], [KEY.public_key()])
    assert not found.ok and found.error is not None
    assert found.error.endswith("its window doesn't end at the record it names"), found.error


def test_an_anchor_whose_root_isn_t_its_window_s_is_refused():
    """The key's holder signs a root over other records: the window's records are there and consecutive, but its root
    isn't theirs. Catches an anchor read for its window's bounds alone."""
    records, prev = [], None
    for i in range(2):
        records.append(seal({"receiptId": f"r{i}", "n": i}, prev, KEY))
        prev = records[-1]["receiptHash"]
    other = resigned(anchor(records, KEY), root="sha256:" + "00" * 32)
    found = check_anchors(records, [other], [KEY.public_key()])
    assert not found.ok and found.error is not None
    assert found.error.endswith("its root isn't its window's (a record it covers was changed)"), found.error


# ---- passkey assertions --------------------------------------------------------------------------------------------


def test_a_passkey_assertion_for_another_text_or_too_short_doesn_t_verify():
    authenticator = Authenticator()
    signed = authenticator.sign("the text")
    assert verify_assertion(authenticator.public_key(), "the text", signed)
    assert not verify_assertion(authenticator.public_key(), "another text", signed)  # its challenge is the text's
    device = ec.generate_private_key(ec.SECP256R1())
    whole = bytes(32) + b"\x05" + bytes(4)  # an RP id hash, its flags (present and verified) and a counter: 37 bytes
    assert verify_assertion(device.public_key(), "the text", _asserted(device, whole))
    assert not verify_assertion(device.public_key(), "the text", _asserted(device, whole[:-1]))


def _asserted(device: ec.EllipticCurvePrivateKey, authenticator_data: bytes) -> str:
    """The device's own signature over "the text" with this authenticator data."""
    client = json.dumps({"type": "webauthn.get", "challenge": b64url(b"the text"), "origin": "https://a.example"})
    signed = authenticator_data + hashlib.sha256(client.encode()).digest()
    return assertion_text(authenticator_data, client.encode(), device.sign(signed, ec.ECDSA(hashes.SHA256())))


def test_a_passkey_assertion_under_a_key_of_another_kind_doesn_t_verify():
    """Ed25519 and P-256 are the kinds a passkey signs with. Catches a key of another curve accepted, one that made
    the signature itself."""
    device = ec.generate_private_key(ec.SECP384R1())
    signed = _asserted(device, bytes(32) + b"\x05" + bytes(4))
    assert not verify_assertion(device.public_key(), "the text", signed)  # pyright: ignore[reportArgumentType]


# ---- a signer's signatures, checked before anyone relies on them ---------------------------------------------------


class _Returns:
    """A signer whose sign() returns what it is given, sync or awaited."""

    kind = "remote"

    def __init__(self, raw: object, *, awaited: bool = False) -> None:
        self.raw, self.fingerprint = raw, KEY.fingerprint
        if awaited:
            self.asign = self._asign

    def public_key(self):
        return KEY.public_key()

    def sign(self, message: bytes) -> object:
        return self.raw

    async def _asign(self, message: bytes) -> object:
        return self.raw


WRONG = f"remote signer {KEY.fingerprint} returned a signature that doesn't verify against its own public key"


@pytest.mark.parametrize("raw", [b"\0" * 63, b"\0" * 65, b"\0" * 64, "ab" * 64, None])
def test_a_signature_of_the_wrong_length_or_that_doesn_t_verify_is_refused(raw):
    with pytest.raises(InvalidRecordSignature) as e:
        checked_signature(_Returns(raw), b"m")  # pyright: ignore[reportArgumentType]
    assert str(e.value) == WRONG


@pytest.mark.parametrize("kind", [None, ""])
def test_a_signer_that_doesn_t_say_its_kind_signs_nothing_awaited_or_not(kind):
    """Catches a record signed, awaited or not, by a signer whose kind the record can't name."""
    signer = _Returns(KEY.sign(b"m"))
    signer.kind = kind  # pyright: ignore[reportAttributeAccessIssue]
    with pytest.raises(TypeError, match="has no kind"):
        checked_signature(signer, b"m")  # pyright: ignore[reportArgumentType]
    with pytest.raises(TypeError, match="has no kind"):
        asyncio.run(achecked_signature(signer, b"m"))  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize("awaited", [True, False])
def test_an_awaited_signature_is_checked_as_a_signature_given_at_once(awaited):
    """With asign() it is awaited; without, sign() runs on a thread. Catches either path returning what it was given
    unchecked."""
    good = KEY.sign(b"m")
    assert asyncio.run(achecked_signature(_Returns(good, awaited=awaited), b"m")) == "ed25519:" + good.hex()  # pyright: ignore[reportArgumentType]
    with pytest.raises(InvalidRecordSignature, match="doesn't verify against its own public key"):
        asyncio.run(achecked_signature(_Returns(b"\0" * 64, awaited=awaited), b"m"))  # pyright: ignore[reportArgumentType]
    assert asyncio.run(achecked_signature(KEY, b"m")) == "ed25519:" + good.hex()  # a LocalSigner signs in place


# ---- errors --------------------------------------------------------------------------------------------------------


def test_errors_share_one_base_and_an_integration_error_keeps_its_code():
    turned_away = IntegrationError("the agent isn't registered", code="agent_unknown")
    assert (str(turned_away), turned_away.code) == ("the agent isn't registered", "agent_unknown")
    assert IntegrationError("no code").code is None
    for kind in (IntegrationError, EngineUnavailable):
        assert issubclass(kind, PolicyServiceError) and issubclass(kind, LinkHashError)
    assert issubclass(InvalidRecordSignature, LinkHashError)
