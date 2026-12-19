"""One chain may hold payment receipts and other linked records: each is read by its own type."""

from linkhash.core import STATEMENT_RECORD, sign_statement, statement_record
from linkhash.core import seal as seal_record
from support.receipts import whole

from linkhash.provo import LocalSigner, seal, verify

LEDGER, ANA = LocalSigner(bytes([1]) * 32), LocalSigner(bytes([2]) * 32)
KEYS = [LEDGER.public_key(), ANA.public_key()]


def _receipt(key: str, prev: str | None, status: str = "settled") -> dict:
    body = whole(
        {
            "receiptId": f"rcpt_{key}",
            "idempotencyKey": key,
            "agent": {"name": "group-ledger", "keyFingerprint": LEDGER.fingerprint, "signer": "local"},
            "outcome": {"status": status},
            "timestamps": {"createdAt": "2026-11-17T14:00:00.000Z"},
        }
    )
    return seal(body, prev, LEDGER)


def _change(seq: int, prev: str | None) -> dict:
    statement = {"v": "policy-trail/1", "type": "policy.deployed", "body": {"version": seq}}
    body = statement_record(
        ledger="group:research",
        seq=seq,
        statement=statement,
        signatures=[sign_statement(ANA, statement)],
        signer=LEDGER,
        created_at="2026-11-17T14:00:00.000Z",
    )
    return seal_record(body, prev, LEDGER, named_key=LEDGER.fingerprint)


def test_a_ledger_of_changes_and_payments_verifies_as_one_chain():
    first = _change(1, None)
    paid = _receipt("k1", first["receiptHash"])
    second = _change(2, paid["receiptHash"])
    report = verify([second, paid, first], KEYS, types=[STATEMENT_RECORD])
    assert (report.ok, report.count, report.chains, report.error) == (True, 3, 1, None)
    assert report.statuses == {"settled": 1}  # the payments only: a change has no payment status


def test_without_its_type_a_statement_record_is_refused_as_a_receipt():
    """Catches a record nobody said how to read passing as a verified receipt."""
    report = verify([_change(1, None)], KEYS)
    assert not report.ok and report.error is not None
    assert report.error.startswith("no public key given for None")


def test_the_payment_checks_still_hold_across_the_other_records():
    """Catches a payment settled twice going unseen because a change sits between its two receipts."""
    paid = _receipt("k1", None)
    change = _change(1, paid["receiptHash"])
    again = _receipt("k1", change["receiptHash"])
    again["receiptId"] = "rcpt_again"
    again = seal(again, change["receiptHash"], LEDGER)
    report = verify([paid, change, again], KEYS, types=[STATEMENT_RECORD])
    assert (report.ok, report.error, report.broken_at) == (False, "idempotencyKey 'k1' settled twice", "rcpt_again")


def test_a_statement_number_skipped_between_payments_is_caught():
    first = _change(1, None)
    paid = _receipt("k1", first["receiptHash"])
    third = _change(3, paid["receiptHash"])
    report = verify([first, paid, third], KEYS, types=[STATEMENT_RECORD])
    assert (report.ok, report.error) == (False, "statement 3 follows statement 1 in its ledger")
