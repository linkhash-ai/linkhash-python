"""Linking and verifying receipts, with nothing kept but what the caller keeps."""

import copy
import json

import pytest
from linkhash.core.canonical import canonicalize, sha256_hex_prefixed
from support.receipts import whole
from support.values import present

from linkhash.provo import GENESIS, LocalSigner, seal, verify

KEY = LocalSigner(bytes(range(32)))
OTHER = LocalSigner(bytes(range(1, 33)))


def body(n, key=None, status="failed", signer=KEY):
    return whole(
        {
            "schemaVersion": "prf/1.0",
            "receiptId": f"rcpt_{n}",
            "idempotencyKey": key or f"k{n}",
            "agent": {"keyFingerprint": signer.fingerprint, "signer": "local"},
            "outcome": {"status": status},
        }
    )


def chain(n, signer=KEY):
    out, prev = [], None
    for i in range(n):
        r = seal(body(i, signer=signer), prev, signer)
        out.append(r)
        prev = r["receiptHash"]
    return out


def test_the_first_receipt_links_to_genesis_and_each_next_one_to_the_last():
    a, b, c = chain(3)
    assert a["prevReceiptHash"] == GENESIS
    assert b["prevReceiptHash"] == a["receiptHash"] and c["prevReceiptHash"] == b["receiptHash"]
    # the hash covers the link: change the link and the hash changes
    body_b = {k: v for k, v in b.items() if k not in ("receiptHash", "signature")}
    assert sha256_hex_prefixed(canonicalize(body_b)) == b["receiptHash"]


def test_a_chain_verifies_in_any_order():
    rs = chain(4)
    report = verify(list(reversed(rs)), [KEY.public_key()])
    assert report.ok and report.count == 4 and report.chains == 1
    assert verify([json.dumps(r) for r in rs], [KEY.public_key()]).ok  # JSON lines too


def test_separate_chains_are_separate():
    report = verify(chain(2) + [seal(body(9), None, KEY)], [KEY.public_key()])
    assert report.ok and report.chains == 2 and report.count == 3


@pytest.mark.parametrize(
    "change, error",
    [
        (lambda rs: rs[1]["outcome"].update(status="settled"), "hash mismatch"),
        (lambda rs: rs.pop(1), "previous receipt is missing"),
        (lambda rs: rs.append(seal(body(7), rs[0]["receiptHash"], KEY)), "fork"),
        (lambda rs: rs.append(copy.deepcopy(rs[0])), "appears twice"),
        (lambda rs: rs[2].update(signature=rs[0]["signature"]), "invalid signature"),
    ],
)
def test_tampering_is_caught(change, error):
    rs = chain(3)
    change(rs)
    report = verify(rs, [KEY.public_key()])
    assert not report.ok and error in report.error, report


def test_the_signing_key_must_be_known():
    rs = chain(2, OTHER)
    assert "no public key" in present(verify(rs, [KEY.public_key()]).error)
    assert verify(rs, [OTHER.public_key()]).ok


def test_a_payment_settled_twice_is_caught():
    a = seal(body(0, key="pay-1", status="settled"), None, KEY)
    b = seal(body(1, key="pay-1", status="settled"), a["receiptHash"], KEY)
    assert "settled twice" in present(verify([a, b], [KEY.public_key()]).error)


def test_a_payment_settled_twice_is_caught_across_chains():
    """Many instances of an agent share its key, each with a chain of its own. Catches one payment settled by two."""
    a, b = (seal(body(n, key="pay-1", status="settled"), None, KEY) for n in (0, 1))
    report = verify([a, b], [KEY.public_key()])
    assert not report.ok and report.error == "idempotencyKey 'pay-1' settled twice"
    other = seal(body(1, key="pay-2", status="settled"), None, KEY)
    assert verify([a, other], [KEY.public_key()]).chains == 2


def test_a_receipt_with_an_empty_payment_key_is_refused():
    """Catches payments under no key, which can't be told apart or seen settled twice."""
    report = verify([seal({**body(0, status="settled"), "idempotencyKey": ""}, None, KEY)], [KEY.public_key()])
    assert not report.ok and "idempotencyKey is the payment's key, a non-empty string" in str(report.error)


def test_a_cut_short_chain_still_verifies():
    """The documented limit: without a store or heads, dropping the newest
    receipts can't be seen from the receipts alone."""
    assert verify(chain(3)[:2], [KEY.public_key()]).ok


@pytest.mark.parametrize("bad", ["sha256:short", 7, "sha256:" + "z" * 64, "SHA256:" + "a" * 64])  # hex, lowercase
def test_prev_hash_must_be_a_receipt_hash(bad):
    with pytest.raises(ValueError, match="receiptHash"):
        seal(body(0), bad, KEY)


def test_hostile_input_is_reported_not_raised():
    assert "unreadable" in present(verify([b"\xff{not json"], [KEY.public_key()]).error)
    assert "unreadable" in present(verify(['{"a": 1, "a": 2}'], [KEY.public_key()]).error)


def test_seal_refuses_a_receipt_that_names_another_key():
    with pytest.raises(ValueError, match="different key"):
        seal(body(0, signer=KEY), None, OTHER)


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r["agent"].update(keyFingerprint=[]),
        lambda r: r["outcome"].update(status=["settled"]),
        lambda r: r.update(idempotencyKey={"k": 1}),
        lambda r: r.pop("receiptId"),
        lambda r: r.update(receiptId=7),
    ],
)
def test_a_receipt_of_the_wrong_shape_is_reported_not_raised(change):
    """Signed or not, a field verify reads that isn't what PRF says is a finding, never a crash."""
    a, b = chain(2)
    edited = copy.deepcopy(b)
    change(edited)
    rehashed = {k: v for k, v in edited.items() if k not in ("receiptHash", "signature")}  # its hash right, unsigned
    rehashed["receiptHash"] = sha256_hex_prefixed(canonicalize(rehashed))
    for bad in (edited, rehashed):
        report = verify([a, bad], [KEY.public_key()])
        assert not report.ok and report.broken_input == 2, report


def test_an_absent_anomalies_hides_nothing():
    """A receipt that settled for more than offered, with its anomalies left out and signed again."""
    r = body(0, status="settled")
    offer = {"amount": {"amount": "1", "currency": "USDC"}, "rail": "x402"}
    r = whole({**r, "offer": offer, "amountSettled": {"amount": "900", "currency": "USDC"}})
    report = verify([seal(r, None, KEY)], [KEY.public_key()])
    assert report.error is not None
    assert not report.ok and "settled_above_offer" in report.error
    fine = whole({**body(0, status="settled"), "offer": offer, "amountSettled": {"amount": "1", "currency": "USDC"}})
    assert verify([seal(fine, None, KEY)], [KEY.public_key()]).ok  # nothing to flag: absent is null


@pytest.mark.parametrize("agreed", ["offer", "intent"])
def test_a_payment_settled_in_another_currency_than_agreed_must_say_so(agreed):
    """0.90 EUR for an offer, or under a ceiling, of 1 USDC: the numbers don't compare. Catches it passing unsaid."""
    usdc = {"amount": "1", "currency": "USDC"}
    terms = {
        "offer": {"offer": {"amount": usdc, "rail": "card"}},
        "intent": {"intent": {"to": {"url": "https://x.example"}, "maxMoney": usdc}},
    }
    paid = whole({**body(0, status="settled"), **terms[agreed], "amountSettled": {"amount": "0.90", "currency": "EUR"}})
    unsaid = verify([seal(paid, None, KEY)], [KEY.public_key()])
    assert not unsaid.ok and "expected ['settled_in_other_currency']" in str(unsaid.error)
    said = verify([seal({**paid, "anomalies": ["settled_in_other_currency"]}, None, KEY)], [KEY.public_key()])
    assert said.ok, said.error


def _resolving(n, target, status, prev):
    r = body(n, key="pay", status=status)
    r["railDetail"] = {"rail": "x402", "resolvesReceiptId": target}
    return seal(r, prev, KEY)


@pytest.mark.parametrize("second", ["failed", "pending"])
def test_a_window_still_catches_a_second_or_open_resolution(second):
    """[failed, unknown, settled resolving #1, then #1 resolved again (or by a pending receipt)]: the whole
    chain fails, and so does the window after #1, though #1 itself is before it."""
    from linkhash.provo.rails.x402 import X402Checks

    first = seal(body(0), None, KEY)
    unknown = seal(body(1, key="pay", status="settlement_unknown"), first["receiptHash"], KEY)
    settled = _resolving(2, "rcpt_1", "settled", unknown["receiptHash"])
    again = _resolving(3, "rcpt_1", second, settled["receiptHash"])
    whole = verify([first, unknown, settled, again], [KEY.public_key()], checks=[X402Checks()])
    window = verify([settled, again], [KEY.public_key()], checks=[X402Checks()], continue_from=unknown["receiptHash"])
    assert not whole.ok and not window.ok, (whole.error, window.error)
    lone = _resolving(2, "rcpt_1", "pending", unknown["receiptHash"])  # not final: it resolves nothing
    lone_window = verify([lone], [KEY.public_key()], checks=[X402Checks()], continue_from=unknown["receiptHash"])
    assert lone_window.error is not None
    assert not lone_window.ok and "isn't final" in lone_window.error


def test_a_receipt_resolves_one_of_its_own_payment_only():
    """Catches a payment whose reply was lost closed by the receipt of another one."""
    unknown = seal(body(1, key="another", status="settlement_unknown"), None, KEY)
    report = verify([unknown, _resolving(2, "rcpt_1", "settled", unknown["receiptHash"])], [KEY.public_key()])
    assert not report.ok and report.error == "x402: it resolves a receipt for another payment"
    own = seal(body(1, key="pay", status="settlement_unknown"), None, KEY)
    assert verify([own, _resolving(2, "rcpt_1", "settled", own["receiptHash"])], [KEY.public_key()]).ok


def test_receipt_ids_are_uuid_v7():
    import uuid

    from linkhash.core.ids import new_record_id

    for _ in range(2000):
        u = uuid.UUID(new_record_id().removeprefix("rcpt_"))
        assert u.version == 7 and u.variant == uuid.RFC_4122


@pytest.mark.parametrize("ms", [1, 1001, 59_999])
def test_latency_is_exact_to_the_millisecond(ms):
    """Catches latencyMs not the finish time its caller gives minus createdAt, to the millisecond."""
    from datetime import UTC, datetime, timedelta

    from linkhash.core.times import rfc3339

    from linkhash.provo.spec import receipt
    from linkhash.provo.spec.outcome import ErrorCode, Outcome, Stage

    start = datetime(2026, 11, 10, 9, 0, 0, 7000, tzinfo=UTC)
    body = receipt.build(
        idempotency_key="k",
        signer=KEY,
        agent_name="a",
        url="https://x.example",
        max_money=None,
        offer=None,
        verdict=None,
        outcome=Outcome.failed(ErrorCode.VALIDATION_FAILED, Stage.VALIDATE),
        rail="x402",
        rail_detail=None,
        created_at=rfc3339(start),
        final_at=rfc3339(start + timedelta(milliseconds=ms)),
    )
    assert body["latencyMs"] == ms and body["timestamps"]["finalAt"] == rfc3339(start + timedelta(milliseconds=ms))


def test_an_unknown_settlement_is_reconciled_ten_minutes_after_its_receipt_s_finish():
    """Catches reconcileBy read off a clock instead of the receipt's own finalAt, or a receipt read back without one."""
    from linkhash.provo.spec import receipt
    from linkhash.provo.spec.outcome import ErrorCode, Outcome, Stage

    body = receipt.build(
        idempotency_key="k",
        signer=KEY,
        agent_name="a",
        url="https://x.example",
        max_money=None,
        offer=None,
        verdict=None,
        outcome=Outcome.failed(ErrorCode.TIMEOUT, Stage.SUBMIT),  # sent, no answer: settlement_unknown
        rail="x402",
        rail_detail=None,
        created_at="2026-11-10T09:00:00.000Z",
        final_at="2026-11-10T09:00:30.000Z",
    )
    assert body["outcome"]["status"] == "settlement_unknown"
    assert body["outcome"]["reconcileBy"] == "2026-11-10T09:10:30.000Z"
    gone = {k: v for k, v in body["outcome"].items() if k != "reconcileBy"}
    with pytest.raises(ValueError, match="settlement_unknown requires reconcileBy"):
        Outcome.from_dict(gone)


@pytest.mark.parametrize(
    "change, said",
    [
        (lambda r: r.pop("outcome"), "malformed receipt: no outcome"),
        (lambda r: [r.pop(k) for k in ("intent", "timestamps", "attempt")], "no intent, attempt, timestamps"),
        (lambda r: r.update(schemaVersion="prf/9.9"), "unknown schemaVersion 'prf/9.9'"),
        (lambda r: r["outcome"].update(status="refunded"), "an outcome POV doesn't allow"),  # not POV's (§5.3)
        (lambda r: r["outcome"].update(status="settled", stage="validate"), "an outcome POV doesn't allow"),
    ],
)
def test_a_signed_receipt_that_isn_t_whole_doesn_t_verify(change, said):
    """Whoever holds the key can sign anything: a receipt must also be whole (PRF §3.1: every field, a known
    schemaVersion) with an outcome POV allows. Catches one that verifies OK with its outcome gone."""
    r = body(0)
    change(r)
    report = verify([seal(r, None, KEY)], [KEY.public_key()])
    assert not report.ok and said in report.error, report.error


@pytest.mark.parametrize("item", [None, 5, [1], "[1, 2]"])
def test_input_that_isn_t_a_receipt_is_reported_never_raised(item):
    report = verify([item], [KEY.public_key()])
    assert report.error is not None
    assert not report.ok and report.error.startswith("unreadable record") and report.broken_at == "input 1"


def test_a_receipt_shows_its_id_status_and_error_when_printed():
    """Catches the error code left out of a failed receipt's repr, or a stray one added to a receipt without one."""
    from linkhash.provo.spec.receipt import Receipt

    failed = {**body(1), "outcome": {"status": "failed", "error": {"code": "limit_exceeded"}}}
    assert repr(Receipt(failed)) == "Receipt(rcpt_1, status=failed, error=limit_exceeded)"
    assert repr(Receipt(body(2, status="settled"))) == "Receipt(rcpt_2, status=settled)"
