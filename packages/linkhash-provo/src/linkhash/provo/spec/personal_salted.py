"""Personal values salted with the receipt key: `SaltedPersonal`.

Each payment has a salt of its own: the receipt key's Ed25519 signature over a fixed text and the payment's
idempotency key. Ed25519 signatures are deterministic, so a payment's salt is the same every time, only the key's
holder can make it, and anyone with the public key can check it (`salt_holds()`). Showing one payment's salt shows
nothing about any other payment's purpose. Nothing is stored.
"""

from __future__ import annotations

import hashlib
import hmac
import threading
import weakref
from collections import OrderedDict
from typing import TYPE_CHECKING

from linkhash.core.signing import achecked_signature, checked_signature, verify_signature

from .personal import MANDATE, PURPOSE

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from linkhash.core.signing import RecordSigner

__all__ = [
    "SALT_TEXT",
    "SaltedPersonal",
    "salt_holds",
    "salt_text",
]

SALT_TEXT = b"linkhash purpose salt/2\n"  # what the receipt key signs, followed by the payment's idempotency key
_PREFIX = "ed25519:"
_KEPT = 256  # salts kept per signer object, newest first: enough for the payments it makes at once


def salt_text(idempotency_key: str) -> bytes:
    """Return what the receipt key signs to make a payment's salt: `SALT_TEXT`, then the idempotency key as UTF-8.

    Args:
        idempotency_key: The payment's idempotency key, as its receipts carry it.
    """
    return SALT_TEXT + idempotency_key.encode("utf-8")


def salt_holds(salt: bytes, public_key: Ed25519PublicKey, idempotency_key: str) -> bool:
    """Return whether `salt` is the salt the key's holder makes for this payment: its signature over
    `salt_text(idempotency_key)`.

    Args:
        salt: The salt kept beside one of the payment's receipts.
        public_key: The agent's receipt public key.
        idempotency_key: The payment's idempotency key, from the receipt (`idempotencyKey`).
    """
    if not isinstance(idempotency_key, str):
        return False
    return verify_signature(public_key, salt_text(idempotency_key), _PREFIX + bytes(salt).hex())


class SaltedPersonal:
    """Personal values salted with the receipt key and kept beside the receipt.

    Use it when a plain hash would give a short purpose away. The purpose hash is
    `"sha256:" + hex(HMAC-SHA256(salt, purpose as UTF-8))`, with the payment's own salt. Beside each receipt it keeps
    the purpose and that salt (in hex): to prove the purpose later, show both. An AP2 mandate is kept beside the
    receipt whole, and `intent.mandate` is null; `intent.mandateRef` still binds the receipt to the mandates by their
    hashes.

    Args:
        raw: Whether to write the purpose as given too, as `intent.purpose`.
    """

    def __init__(self, raw: bool = False) -> None:
        self.raw = raw
        # each signer's salts by idempotency key, with its key fingerprint, for as long as the signer object lives
        self._salts: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
        self._lock = threading.Lock()

    def _cached(self, signer: RecordSigner, idempotency_key: str) -> bytes | None:
        try:
            found = self._salts.get(signer)
        except TypeError:  # a signer object that can't be kept track of: its salts are made each time
            return None
        if found is None or found[0] != signer.fingerprint:
            return None
        return found[1].get(idempotency_key)

    def _keep(self, signer: RecordSigner, idempotency_key: str, signature: str) -> bytes:
        salt = bytes.fromhex(signature.removeprefix(_PREFIX))
        with self._lock:
            try:
                found = self._salts.get(signer)
                if found is None or found[0] != signer.fingerprint:
                    found = (signer.fingerprint, OrderedDict())
                    self._salts[signer] = found
            except TypeError:
                return salt
            found[1][idempotency_key] = salt
            while len(found[1]) > _KEPT:
                found[1].popitem(last=False)
        return salt

    def salt(self, signer: RecordSigner, idempotency_key: str) -> bytes:
        """Return a payment's salt: the receipt key's 64-byte Ed25519 signature over `salt_text(idempotency_key)`.

        Args:
            signer: The receipt signer.
            idempotency_key: The payment's idempotency key.
        """
        found = self._cached(signer, idempotency_key)
        if found is not None:
            return found
        return self._keep(signer, idempotency_key, checked_signature(signer, salt_text(idempotency_key)))

    async def aprepare(self, signer: RecordSigner, idempotency_key: str) -> None:
        """Make a payment's salt now, awaiting its signature, so the payment needn't wait for it.

        Useful for a key held in a KMS or a vault.

        Args:
            signer: The receipt signer.
            idempotency_key: The payment's idempotency key.
        """
        if self._cached(signer, idempotency_key) is None:
            self._keep(signer, idempotency_key, await achecked_signature(signer, salt_text(idempotency_key)))

    def hash(
        self,
        purpose: str,
        signer: RecordSigner | None = None,
        *,
        idempotency_key: str | None = None,
        salt: bytes | None = None,
    ) -> str:
        """Return the `purposeHash` for a purpose, from the receipt signer and the payment's idempotency key, or from
        the salt kept beside one of its receipts.

        Args:
            purpose: The purpose as given.
            signer: The receipt signer. Give this and `idempotency_key`, or `salt`.
            idempotency_key: The payment's idempotency key, with `signer`.
            salt: The salt kept beside a receipt.

        Raises:
            TypeError: Neither or both of `signer` and `salt` are given, or `signer` without `idempotency_key`.
        """
        if (signer is None) == (salt is None):
            raise TypeError("hash: give the receipt signer and the idempotency key, or the salt")
        if salt is not None:
            key = bytes(salt)
        elif idempotency_key is None:
            raise TypeError("hash: a payment's salt is made for its idempotency key: give idempotency_key")
        else:
            assert signer is not None  # one of signer and salt is given (checked above)
            key = self.salt(signer, idempotency_key)
        return "sha256:" + hmac.new(key, purpose.encode("utf-8"), hashlib.sha256).hexdigest()

    def kept(
        self, kind: str, value: str, signer: RecordSigner, *, idempotency_key: str
    ) -> tuple[dict, dict | str | None]:
        """Return the receipt's fields for a value, and what to keep beside it. See `Personal.kept`.

        Args:
            kind: "purpose" or "mandate".
            value: The value as given.
            signer: The receipt signer, whose signature salts the purpose.
            idempotency_key: The payment's idempotency key, which gives the payment a salt of its own.

        Raises:
            ValueError: `kind` is neither.
        """
        if kind == MANDATE:
            return {"mandate": None}, value
        if kind != PURPOSE:
            raise ValueError(f"SaltedPersonal keeps a purpose or a mandate, not {kind!r}")
        salt = self.salt(signer, idempotency_key)
        fields = {"purposeHash": self.hash(value, salt=salt)}
        if self.raw:
            fields["purpose"] = value
        return fields, {"purpose": value, "salt": salt.hex()}
