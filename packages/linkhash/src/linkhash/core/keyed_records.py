"""A record signer (a `RecordSigner`) whose Ed25519 key is held behind the signer interface (`KeyedSigner`), by name.

signer = record_signer(kms, "receipts")   # seals records with the key the KMS holds as "receipts"
record = seal(body, prev_hash, signer)
"""

from __future__ import annotations

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .signers import ED25519, KeyedSigner
from .signing import SignerKind, fingerprint_of

__all__ = ["KeyedRecordSigner", "record_signer"]


class KeyedRecordSigner:
    """A `RecordSigner` that signs with an Ed25519 key a `KeyedSigner` holds, as `record_signer()` makes it.

    Args:
        keyed_signer: The signer that holds the key.
        ref: The key's name there.
        use: What each signature is for, as the holder is told it (`{"use": use}`), so a holder can allow a key
            only for its records.

    Attributes:
        kind: `SignerKind.LOCAL` when the holder keeps the key in this process, else `SignerKind.REMOTE`.
        fingerprint: The key's fingerprint.
    """

    def __init__(self, keyed_signer: KeyedSigner, ref: str, *, use: str = "record") -> None:
        self._keyed_signer, self._ref, self._use = keyed_signer, ref, use
        self.kind = SignerKind.LOCAL if keyed_signer.backend_of(ref) == "local" else SignerKind.REMOTE
        self.fingerprint = fingerprint_of(self.public_key())

    def public_key(self) -> Ed25519PublicKey:
        """Return the key's public half, from its holder."""
        return Ed25519PublicKey.from_public_bytes(self._keyed_signer.public_key_of(self._ref, ED25519))

    def sign(self, message: bytes) -> bytes:
        """Sign a message with the held key.

        Args:
            message: The bytes to sign: a record's hash.

        Returns:
            The 64-byte Ed25519 signature.
        """
        return self._keyed_signer.sign_with(self._ref, ED25519, message, {"use": self._use})

    def __repr__(self) -> str:
        return f"KeyedRecordSigner({self._ref!r}, kind={str(self.kind)!r})"


def record_signer(keyed_signer: KeyedSigner, ref: str, *, use: str = "record") -> KeyedRecordSigner:
    """Return a record signer backed by an Ed25519 key a `KeyedSigner` holds.

    Args:
        keyed_signer: The signer that holds the key: a `LocalSigner`, or a KMS's.
        ref: The key's name there.
        use: What each signature is for, as the holder is told it.

    Returns:
        The signer, for `seal()` and anything else that takes a `RecordSigner`.
    """
    return KeyedRecordSigner(keyed_signer, ref, use=use)
