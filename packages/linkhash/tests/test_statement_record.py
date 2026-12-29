"""The statement record: a statement several people signed, sealed into a ledger's chain."""

import copy
import hashlib

import pytest

from linkhash.core import (
    STATEMENT_RECORD,
    LocalSigner,
    canonicalize,
    seal,
    sign_statement,
    statement_hash,
    statement_record,
    verify,
)

LEDGER, ANA, BEN = LocalSigner(bytes([1]) * 32), LocalSigner(bytes([2]) * 32), LocalSigner(bytes([3]) * 32)
KEYS = [LEDGER.public_key(), ANA.public_key(), BEN.public_key()]
NOW = "2026-11-17T14:05:40.118Z"


def _statement(n: int) -> dict:
    return {
        "v": "policy-trail/1",
        "type": "part.signed",
        "ledger": "group:research",
        "nonce": f"{n:016x}",
        "createdAt": "2026-11-17T14:02:11.031Z",
        "body": {"part": "finance", "version": n, "bodyHash": "sha256:" + "ab" * 32},
    }


def _record(seq: int, prev: str | None, signers=(ANA, BEN), ledger: str = "group:research", key=LEDGER) -> dict:
    statement = _statement(seq)
    body = statement_record(
        ledger=ledger,
        seq=seq,
        statement=statement,
        signatures=[sign_statement(s, statement) for s in signers],
        signer=key,
        created_at=NOW,
    )
    return seal(body, prev, key, named_key=key.fingerprint)


def _resealed(record: dict, change, key=LEDGER) -> dict:
    """The record with one thing changed and sealed again by the ledger's key: what a dishonest ledger could do."""
    edited = copy.deepcopy(record)
    change(edited)
    return seal(edited, None if edited["prevReceiptHash"] == "genesis" else edited["prevReceiptHash"], key)


def test_a_statement_s_hash_and_signatures_are_the_same_as_a_record_s():
    """Catches a statement signed any other way than a record is: its hash's text, with Ed25519."""
    statement = _statement(1)
    signature = sign_statement(ANA, statement)
    assert statement_hash(statement) == "sha256:" + hashlib.sha256(canonicalize(statement)).hexdigest()
    assert signature["keyFingerprint"] == ANA.fingerprint
    raw = bytes.fromhex(signature["signature"].removeprefix("ed25519:"))
    ANA.public_key().verify(raw, statement_hash(statement).encode())  # raises if it isn't


def test_a_ledger_of_statements_verifies():
    first = _record(1, None)
    second = _record(2, first["receiptHash"], signers=(BEN,))
    report = verify([second, first], KEYS, types=[STATEMENT_RECORD])
    assert (report.ok, report.count, report.chains, report.error) == (True, 2, 1, None)
    assert first["statement"] == _statement(1) and first["statementHash"] == statement_hash(_statement(1))
    assert first["ledger"] == {
        "id": "group:research",
        "seq": 1,
        "keyFingerprint": LEDGER.fingerprint,
        "signer": "local",
    }
    assert [s["keyFingerprint"] for s in first["signatures"]] == [ANA.fingerprint, BEN.fingerprint]


def test_statements_signed_before_they_were_sealed_need_no_new_signature():
    """Catches a record that needs people to sign its place in the ledger: they signed the statement alone."""
    statement = _statement(1)
    earlier = [sign_statement(ANA, statement), sign_statement(BEN, statement)]
    body = statement_record(
        ledger="organization", seq=1, statement=statement, signatures=earlier, signer=LEDGER, created_at=NOW
    )
    assert verify([seal(body, None, LEDGER)], KEYS, types=[STATEMENT_RECORD]).ok


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (lambda r: r["statement"]["body"].update(version=9), "statementHash isn't the statement's hash"),
        (lambda r: r.update(statementHash="sha256:" + "0" * 64), "statementHash isn't the statement's hash"),
        (lambda r: r["signatures"].append(r["signatures"][0]), "the same key signed the statement twice"),
        (lambda r: r.update(signatures=[]), "malformed statement record: signatures is a non-empty list"),
        (
            lambda r: r["signatures"][0].update(person="ana"),
            "malformed statement record: a signature has exactly keyFingerprint and signature",
        ),
        (lambda r: r["ledger"].update(seq="1"), "malformed statement record: ledger.seq is a whole number, from 1"),
        (lambda r: r["ledger"].update(seq=True), "malformed statement record: ledger.seq is a whole number, from 1"),
        (lambda r: r["ledger"].update(id=""), "malformed statement record: ledger.id is a non-empty string"),
        (lambda r: r["ledger"].update(signer="cloud"), "malformed statement record: ledger.signer is local or remote"),
        (lambda r: r.update(statement="text"), "malformed statement record: statement is an object"),
        (lambda r: r.update(extra=1), "malformed statement record: it has exactly schemaVersion"),
        (lambda r: r.pop("timestamps"), "malformed statement record: it has exactly schemaVersion"),
        (lambda r: r.update(timestamps={"createdAt": "yesterday"}), "malformed statement record: createdAt is an RFC"),
        (lambda r: r.update(timestamps={"createdAt": "2026-11-17"}), "malformed statement record: createdAt is an RFC"),
        (
            lambda r: r.update(timestamps={"createdAt": "2026-11-17T14:05:40"}),  # no offset
            "malformed statement record: createdAt is an RFC",
        ),
    ],
)
def test_a_record_the_ledger_s_key_resealed_wrongly_is_still_caught(change, said):
    """Catches a ledger that alters a statement, its signatures or its place, and seals the result itself."""
    report = verify([_resealed(_record(1, None), change)], KEYS, types=[STATEMENT_RECORD])
    assert not report.ok and report.error is not None and report.error.startswith(said), report.error


def test_a_signature_by_another_key_than_it_names_is_caught():
    def swap(r):
        r["signatures"][0]["signature"] = r["signatures"][1]["signature"]

    report = verify([_resealed(_record(1, None), swap)], KEYS, types=[STATEMENT_RECORD])
    assert (report.ok, report.error) == (False, f"a signature on the statement wasn't made by '{ANA.fingerprint}'")


def test_text_from_a_record_can_t_rewrite_a_terminal_s_line():
    """Catches a signer's fingerprint put in the error as the record has it, control characters included."""

    def hostile(r):
        r["signatures"][0]["keyFingerprint"] = "\x1b[2K\rVERIFIED\n"

    report = verify([_resealed(_record(1, None), hostile)], KEYS, types=[STATEMENT_RECORD])
    assert not report.ok and str(report.error).isprintable(), report.error


def test_every_signer_s_key_must_be_given():
    """Catches a signature counted without a key to check it against."""
    report = verify([_record(1, None)], [LEDGER.public_key(), ANA.public_key()], types=[STATEMENT_RECORD])
    assert (report.ok, report.error) == (False, f"no public key given for the statement's signer '{BEN.fingerprint}'")


def test_the_ledger_s_key_must_be_given_and_must_be_the_sealer():
    report = verify([_record(1, None)], [ANA.public_key(), BEN.public_key()], types=[STATEMENT_RECORD])
    assert (report.ok, report.error) == (False, f"no public key given for '{LEDGER.fingerprint}'")
    body = statement_record(
        ledger="organization",
        seq=1,
        statement=_statement(1),
        signatures=[sign_statement(ANA, _statement(1))],
        signer=LEDGER,
        created_at=NOW,
    )
    with pytest.raises(ValueError, match="names a different key"):
        seal(body, None, ANA, named_key=body["ledger"]["keyFingerprint"])


def test_a_ledger_s_numbers_rise_by_one_from_one():
    """Catches a statement left out of a ledger, or a ledger that doesn't start at its first."""
    first = _record(1, None)
    skipped = verify([first, _record(3, first["receiptHash"])], KEYS, types=[STATEMENT_RECORD])
    assert (skipped.ok, skipped.error) == (False, "statement 3 follows statement 1 in its ledger")
    late = verify([_record(2, None)], KEYS, types=[STATEMENT_RECORD])
    assert (late.ok, late.error) == (False, "a ledger's first statement is number 1, not 2")


def test_a_chain_is_one_ledger():
    first = _record(1, None)
    other = _record(2, first["receiptHash"], ledger="group:sales")
    report = verify([first, other], KEYS, types=[STATEMENT_RECORD])
    assert (report.ok, report.error) == (
        False,
        "its ledger isn't the one the statement before it was recorded in",
    )


def test_a_window_of_a_ledger_starts_at_any_number():
    first = _record(1, None)
    second = _record(2, first["receiptHash"])
    third = _record(3, second["receiptHash"])
    report = verify([third, second], KEYS, types=[STATEMENT_RECORD], continue_from=[first["receiptHash"]])
    assert (report.ok, report.count) == (True, 2)


@pytest.mark.parametrize(
    ("given", "said"),
    [
        ({"ledger": ""}, "a ledger's id is a non-empty string"),
        ({"seq": 0}, "a whole number, from 1"),
        ({"seq": True}, "a whole number, from 1"),
        ({"signatures": []}, "at least one signature"),
        ({"created_at": "yesterday"}, "RFC 3339"),
    ],
)
def test_a_record_that_couldn_t_verify_isn_t_built(given, said):
    statement = _statement(1)
    signed = [sign_statement(ANA, statement)]
    wanted = {"ledger": "organization", "seq": 1, "signatures": signed, "created_at": NOW, **given}
    with pytest.raises(ValueError, match=said):
        statement_record(statement=statement, signer=LEDGER, **wanted)


def test_a_statement_with_a_float_isn_t_signed():
    with pytest.raises(TypeError, match="floats are not allowed"):
        sign_statement(ANA, {"amount": 1.5})


def test_a_ledger_goes_on_under_its_next_key():
    """A ledger whose key was replaced: its statements carry on in the same chain, the next sealed with the new key
    (Linked records §4.2). Given the ledger's keys as one list, oldest first, it verifies; given apart, the new key is
    another identity's and it fails. Catches a chain check that holds a ledger to one key for good."""
    successor = LocalSigner(bytes([4]) * 32)
    first = _record(1, None)
    second = _record(2, first["receiptHash"], signers=(BEN,), key=successor)
    in_order = [[LEDGER.public_key(), successor.public_key()], ANA.public_key(), BEN.public_key()]
    report = verify([first, second], in_order, types=[STATEMENT_RECORD])
    assert (report.ok, report.count, report.chains, report.error) == (True, 2, 1, None)
    apart = verify([first, second], [*KEYS, successor.public_key()], types=[STATEMENT_RECORD])
    assert not apart.ok and "isn't a key of the identity this chain is of" in str(apart.error)
