"""Signers: an Ed25519 key, wherever it is held."""

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from linkhash.core import InvalidRecordSignature, LocalSigner, RecordSigner, SignerKind, fingerprint_of, seal


def test_a_signer_made_from_its_seed_is_the_same_signer():
    """Catches a key that can't be restored from what was saved."""
    signer = LocalSigner.generate()
    restored = LocalSigner(signer.seed())
    assert restored.fingerprint == signer.fingerprint == fingerprint_of(signer.public_key())
    assert signer.fingerprint.startswith("ed25519:") and len(signer.fingerprint) == 8 + 64
    assert signer.kind == SignerKind.LOCAL == "local"
    assert isinstance(signer, RecordSigner)


@pytest.mark.parametrize("seed", [b"short", "x" * 32, None])
def test_a_seed_is_32_bytes(seed):
    """Catches a signer built from something that isn't an Ed25519 seed."""
    with pytest.raises(ValueError, match="32 bytes"):
        LocalSigner(seed)


class _Lying:
    """A remote signer that returns another key's signature."""

    kind = SignerKind.REMOTE

    def __init__(self):
        self._named, self._other = LocalSigner.generate(), LocalSigner.generate()
        self.fingerprint = self._named.fingerprint

    def public_key(self) -> Ed25519PublicKey:
        return self._named.public_key()

    def sign(self, message: bytes) -> bytes:
        return self._other.sign(message)


def test_a_signer_whose_signature_doesn_t_verify_seals_nothing():
    """Catches a record sealed with a signature that would fail verification later."""
    with pytest.raises(InvalidRecordSignature, match="doesn't verify against its own public key"):
        seal({"receiptId": "rcpt_1"}, None, _Lying())
