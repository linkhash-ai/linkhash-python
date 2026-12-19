"""Record signers: the Ed25519 key that signs each record's hash, wherever it is held.

Every record signer makes the same signature, over the record's `receiptHash` as text. Only where the key lives
differs: this process's memory, a key management service, a hardware module or a signing service. So the
`RecordSigner` interface is small, and anything implementing it can seal records.
"""

import asyncio
import hashlib
import re
from enum import StrEnum
from typing import Protocol, runtime_checkable

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from . import secp256k1
from .errors import LinkHashError
from .signers import CURVES, ED25519, SignerRefused

__all__ = [
    "InvalidRecordSignature",
    "LocalSigner",
    "RecordSigner",
    "SignerKind",
    "achecked_signature",
    "checked_signature",
    "fingerprint_of",
    "format_signature",
    "signature_bytes",
    "verify_signature",
]


class SignerKind(StrEnum):
    """Where a record signer's key is held, as a receipt's `agent.signer` records it."""

    LOCAL = "local"
    REMOTE = "remote"


class InvalidRecordSignature(LinkHashError):
    """Raised when a signer returns a signature that doesn't verify against its own public key.

    Nothing was written: the record isn't sealed.
    """


@runtime_checkable
class RecordSigner(Protocol):
    """One Ed25519 key that seals records, wherever it is held.

    `LocalSigner` implements it for a key in this process's memory. Implement it yourself for a key held elsewhere.
    """

    @property
    def kind(self) -> SignerKind | str:  # read-only, so a signer may say just which it is (LocalSigner: LOCAL)
        """Whether the key is held locally or remotely (a `SignerKind`), recorded in every receipt."""
        ...

    @property
    def fingerprint(self) -> str:
        """The key's fingerprint, as `fingerprint_of()` gives it. Records name their key by it."""
        ...

    def public_key(self) -> Ed25519PublicKey:
        """Return the key's public half."""
        ...

    def sign(self, message: bytes) -> bytes:
        """Sign a message.

        Args:
            message: The bytes to sign: a record's hash, as UTF-8 text.

        Returns:
            The raw 64-byte Ed25519 signature.
        """
        ...


def fingerprint_of(public_key: Ed25519PublicKey | ec.EllipticCurvePublicKey) -> str:
    """Return a public key's fingerprint: its kind and the SHA-256 of its public bytes.

    An Ed25519 key's bytes are its raw 32 bytes. A P-256 key's, such as most devices' passkeys, are its 65-byte
    uncompressed point.

    Args:
        public_key: An Ed25519 or P-256 public key.

    Returns:
        "ed25519:" or "p256:" and 64 hex digits.
    """
    if isinstance(public_key, ec.EllipticCurvePublicKey):
        point = public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        return "p256:" + hashlib.sha256(point).hexdigest()
    raw = public_key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return "ed25519:" + hashlib.sha256(raw).hexdigest()


def format_signature(raw: bytes) -> str:
    """Return a raw signature as records store it: "ed25519:" and its 64 bytes in hex.

    Args:
        raw: The signature's 64 bytes.
    """
    return "ed25519:" + raw.hex()


_SIGNATURE_HEX = re.compile(r"[0-9a-f]{128}|[0-9A-F]{128}", re.ASCII)


def signature_bytes(signature: object) -> bytes:
    """Return the 64 bytes of a stored signature, "ed25519:" and 128 hex digits.

    The digits must be all lowercase or all uppercase, with nothing else, so that a signature has one way to be
    written. Raises ValueError for anything else.

    Args:
        signature: The signature as a record stores it.
    """
    if not isinstance(signature, str) or not signature.startswith("ed25519:"):
        raise ValueError('a signature is "ed25519:" and its hex')
    hexsig = signature.removeprefix("ed25519:")
    if not _SIGNATURE_HEX.fullmatch(hexsig):
        raise ValueError("an Ed25519 signature is 128 hex digits, in one case, with nothing between them")
    return bytes.fromhex(hexsig)


def checked_signature(signer: RecordSigner, message: bytes) -> str:
    """Sign a message and verify the signature against the signer's own public key before anyone relies on it.

    A broken or hostile remote signer fails here, rather than producing a record that fails verification later.
    Raises InvalidRecordSignature if the signature doesn't verify, and TypeError, before anything is signed, for a
    signer that doesn't say what kind it is.

    Args:
        signer: The record signer.
        message: What to sign, such as a record's hash as text.
    """
    _has_kind(signer)
    return _checked(signer, signer.sign(message), message)


async def achecked_signature(signer: RecordSigner, message: bytes) -> str:
    """Do what `checked_signature()` does without blocking the event loop.

    Uses the signer's own `asign()` if it has one, signs in place for a `LocalSigner` (its key is in memory), and
    otherwise runs `sign()` on a thread, since it may wait on a remote holder.

    Args:
        signer: The record signer.
        message: What to sign, such as a record's hash as text.
    """
    _has_kind(signer)
    asign = getattr(signer, "asign", None)
    if asign is not None:
        raw = await asign(message)
    elif isinstance(signer, LocalSigner):
        raw = signer.sign(message)
    else:
        raw = await asyncio.to_thread(signer.sign, message)
    return _checked(signer, raw, message)


def _has_kind(signer: object) -> None:
    """Refuse a signer with no `kind`: each record it seals names what kind of signer sealed it."""
    kind = getattr(signer, "kind", None)
    if not isinstance(kind, str) or not kind:
        raise TypeError(
            f"{type(signer).__name__} has no kind: a RecordSigner says what holds its key, as a non-empty string "
            "(a SignerKind, such as SignerKind.LOCAL), in its kind property"
        )


def _checked(signer: RecordSigner, raw: object, message: bytes) -> str:
    try:
        if not isinstance(raw, (bytes, bytearray)) or len(raw) != 64:
            raise InvalidSignature()
        signer.public_key().verify(bytes(raw), message)
    except InvalidSignature:
        raise InvalidRecordSignature(
            f"{signer.kind} signer {signer.fingerprint} returned a signature that "
            "doesn't verify against its own public key"
        ) from None
    return format_signature(bytes(raw))


def verify_signature(public_key: Ed25519PublicKey, message: bytes, signature: object) -> bool:
    """Return whether a stored signature is the given key's signature over a message.

    Args:
        public_key: The Ed25519 public key that should have signed.
        message: The signed bytes.
        signature: The signature as records store it: "ed25519:" and 128 hex digits.

    Returns:
        True if it verifies. False if it doesn't, or if `signature` isn't written as a signature.
    """
    try:
        public_key.verify(signature_bytes(signature), message)
        return True
    except (InvalidSignature, ValueError, AttributeError, TypeError):
        return False


class LocalSigner:
    """A signer whose keys are held in this process's memory, from bytes you pass in.

    It reads no files, so keep the bytes wherever you keep secrets. It is both a `RecordSigner`, signing records with
    `seed`, and a `KeyedSigner`, holding further keys and API keys by name. As a keyed signer, the seed's key is
    named "receipt".

    Args:
        seed: The record key's 32-byte Ed25519 seed (RFC 8032).
        keys: More keys by name, each 32 private bytes: an Ed25519 seed or a secp256k1 private key, used as the
            curve a signing request names.
        secrets: API keys by name, for `secret()`.

    Raises:
        ValueError: The seed, or one of `keys`, isn't 32 bytes.
    """

    kind = SignerKind.LOCAL
    backend = "local"
    RECEIPT = "receipt"  # the name its seed's key goes by, as a keyed signer

    def __init__(
        self, seed: bytes, *, keys: dict[str, bytes] | None = None, secrets: dict[str, str] | None = None
    ) -> None:
        if not isinstance(seed, (bytes, bytearray)) or len(seed) != 32:
            raise ValueError("an Ed25519 seed is 32 bytes")
        self._hold({self.RECEIPT: bytes(seed)}, keys, secrets)

    @classmethod
    def keys_only(cls, *, keys: dict[str, bytes] | None = None, secrets: dict[str, str] | None = None) -> "LocalSigner":
        """Make a LocalSigner that holds no record key, only keys and secrets for the keyed interface.

        For when another signer seals the records.

        Args:
            keys: Keys by name, each 32 private bytes.
            secrets: API keys by name.

        Returns:
            The signer. Its record-signer methods raise SignerRefused.
        """
        made = cls.__new__(cls)
        made._hold({}, keys, secrets)
        return made

    def _hold(self, held: dict[str, bytes], keys: dict[str, bytes] | None, secrets: dict[str, str] | None) -> None:
        for ref, key in (keys or {}).items():
            if not isinstance(key, (bytes, bytearray)) or len(key) != 32:
                raise ValueError(f"key {ref!r}: 32 private bytes (an Ed25519 seed, or a secp256k1 private key)")
            held[ref] = bytes(key)
        self._keys, self._secrets = held, dict(secrets or {})

    @classmethod
    def generate(cls) -> "LocalSigner":
        """Make a LocalSigner with a new random record key.

        Save `seed()` somewhere safe. Without it, the records the key signs can't be verified once the process ends.
        """
        key = Ed25519PrivateKey.generate()
        return cls(
            key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
        )

    def seed(self) -> bytes:
        """Return the record key's 32-byte seed, to keep somewhere safe."""
        return self._private.private_bytes(
            serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()
        )

    @property
    def _private(self) -> Ed25519PrivateKey:
        """The record key."""
        if self.RECEIPT not in self._keys:
            raise SignerRefused("this LocalSigner holds no record key: it was made with no seed")
        return Ed25519PrivateKey.from_private_bytes(self._keys[self.RECEIPT])

    # ---- as a record signer ----------------------------------------------------------------

    @property
    def fingerprint(self) -> str:
        """The record key's fingerprint, as `fingerprint_of()` gives it."""
        return fingerprint_of(self._private.public_key())

    def public_key(self) -> Ed25519PublicKey:
        """Return the record key's public half."""
        return self._private.public_key()

    def sign(self, message: bytes) -> bytes:
        """Sign a message with the record key.

        Args:
            message: The bytes to sign.

        Returns:
            The raw 64-byte Ed25519 signature.
        """
        return self._private.sign(message)

    # ---- as a keyed signer -----------------------------------------------------------------

    def public_key_of(self, ref: str, curve: str) -> bytes:
        """Return the public half of a named key.

        Args:
            ref: The key's name.
            curve: "secp256k1" or "ed25519".

        Returns:
            For secp256k1, x || y (64 bytes). For ed25519, the 32-byte public key.

        Raises:
            SignerRefused: No key by that name, or an unknown curve.
        """
        key = self._key(ref, curve)
        if curve == ED25519:
            return Ed25519PrivateKey.from_private_bytes(key).public_key().public_bytes_raw()
        return secp256k1.public_key(key)

    def sign_with(self, ref: str, curve: str, data: bytes, context: dict) -> bytes:
        """Sign with a named key.

        Args:
            ref: The key's name.
            curve: "secp256k1" or "ed25519".
            data: For secp256k1, a 32-byte digest. For ed25519, the message itself.
            context: What the signature is for. A LocalSigner doesn't record it.

        Returns:
            For secp256k1, r || s || v (65 bytes). For ed25519, 64 bytes.

        Raises:
            SignerRefused: No key by that name, or an unknown curve.
        """
        key = self._key(ref, curve)
        if curve == ED25519:
            return Ed25519PrivateKey.from_private_bytes(key).sign(data)
        return secp256k1.sign_digest(key, data)

    def secret(self, ref: str) -> str:
        """Return an API key held by name.

        Args:
            ref: The secret's name.

        Raises:
            SignerRefused: No secret by that name.
        """
        if ref not in self._secrets:
            raise SignerRefused(f"no secret {ref!r} is held here")
        return self._secrets[ref]

    def backend_of(self, ref: str) -> str:
        """Return what holds a key: "local" for every key here.

        Args:
            ref: The key's name.
        """
        return self.backend

    def _key(self, ref: str, curve: str | None) -> bytes:
        if curve not in CURVES:
            raise SignerRefused(f"no key of curve {curve!r} is held here (held: {', '.join(CURVES)})")
        if ref not in self._keys:
            raise SignerRefused(f"no key {ref!r} is held here")
        return self._keys[ref]
