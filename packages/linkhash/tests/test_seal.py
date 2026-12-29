"""Sealing: a record linked to the one before it, hashed and signed, whatever it says."""

import hashlib

import pytest

from linkhash.core import GENESIS, LocalSigner, canonicalize, is_hash, seal, verify_signature

SIGNER = LocalSigner(bytes(range(32)))


def _body(n: int) -> dict:
    return {"schemaVersion": "example/1", "receiptId": f"rcpt_{n}", "note": f"record {n}"}


def test_the_first_record_links_to_genesis_and_the_next_to_its_hash():
    """Catches a link that points anywhere but the previous record's hash."""
    first = seal(_body(1), None, SIGNER)
    second = seal(_body(2), first["receiptHash"], SIGNER)
    assert first["prevReceiptHash"] == GENESIS
    assert second["prevReceiptHash"] == first["receiptHash"]


def test_the_hash_covers_everything_but_itself_and_the_signature():
    """Catches a hash computed over other bytes than the record's canonical form with its link."""
    record = seal(_body(1), None, SIGNER)
    hashed = {k: v for k, v in record.items() if k not in ("receiptHash", "signature")}
    assert record["receiptHash"] == "sha256:" + hashlib.sha256(canonicalize(hashed)).hexdigest()
    assert is_hash(record["receiptHash"])


def test_the_signature_is_over_the_hash_s_text():
    """Catches a signature over the hash's raw bytes, or by another key."""
    record = seal(_body(1), None, SIGNER)
    assert verify_signature(SIGNER.public_key(), record["receiptHash"].encode(), record["signature"])
    assert not verify_signature(
        LocalSigner.generate().public_key(), record["receiptHash"].encode(), record["signature"]
    )
    assert not verify_signature(SIGNER.public_key(), bytes.fromhex(record["receiptHash"][7:]), record["signature"])


def test_a_signature_has_one_way_to_be_written():
    """128 hex digits in one case after "ed25519:", nothing else: the same signature with spaces, a newline, or mixed
    case inside would have read as the same bytes. Catches a lax hex reader taking another spelling of a signature."""
    record = seal(_body(1), None, SIGNER)
    message, hexsig = record["receiptHash"].encode(), record["signature"].removeprefix("ed25519:")
    assert verify_signature(SIGNER.public_key(), message, "ed25519:" + hexsig.upper())
    for spelled in (
        f"{hexsig[:64]} {hexsig[64:]}",
        f" {hexsig}",
        f"{hexsig}\n",
        hexsig[:64] + hexsig[64:].upper(),
        "0x" + hexsig,
    ):
        assert not verify_signature(SIGNER.public_key(), message, "ed25519:" + spelled), spelled
    assert not verify_signature(SIGNER.public_key(), message, "ED25519:" + hexsig)
    assert not verify_signature(SIGNER.public_key(), message, None)


def test_sealing_again_replaces_the_link_fields_and_leaves_the_body():
    """Catches a seal that keeps a stale hash or signature from the body it was given."""
    first = seal(_body(1), None, SIGNER)
    again = seal({**first, "note": "edited"}, first["receiptHash"], SIGNER)
    assert again["note"] == "edited"
    assert again["prevReceiptHash"] == first["receiptHash"]
    assert again["receiptHash"] != first["receiptHash"]


@pytest.mark.parametrize("bad", ["", "genesis", "sha256:abc", "SHA256:" + "0" * 64, "sha256:" + "AB" * 32, 7])
def test_prev_hash_is_a_hash_or_none(bad):
    """Catches a record sealed onto something that can't be a previous record."""
    with pytest.raises(ValueError, match="prev_hash must be a receiptHash"):
        seal(_body(1), bad, SIGNER)


def test_a_record_that_names_another_key_isn_t_sealed():
    """Catches a record signed by a key other than the one it says wrote it."""
    with pytest.raises(ValueError, match="names a different key"):
        seal(_body(1), None, SIGNER, named_key=LocalSigner.generate().fingerprint)
    assert seal(_body(1), None, SIGNER, named_key=SIGNER.fingerprint)["signature"]


def test_a_float_can_t_be_sealed():
    """Catches a record whose bytes two readers could write differently."""
    with pytest.raises(TypeError, match="floats are not allowed"):
        seal({**_body(1), "amount": 1.5}, None, SIGNER)


class NoKind:
    """A signer that signs correctly but doesn't say what kind it is."""

    def __init__(self, inner: LocalSigner) -> None:
        self.inner, self.fingerprint = inner, inner.fingerprint

    def public_key(self):
        return self.inner.public_key()

    def sign(self, message: bytes) -> bytes:
        return self.inner.sign(message)


def test_a_signer_with_no_kind_is_refused_before_it_signs():
    """Catches a record sealed by a signer whose kind the record can't name, found only when it is checked later."""
    with pytest.raises(TypeError, match="NoKind has no kind: a RecordSigner says what holds its key"):
        seal({"recordId": "r1"}, None, NoKind(LocalSigner(bytes(32))))  # pyright: ignore[reportArgumentType]
