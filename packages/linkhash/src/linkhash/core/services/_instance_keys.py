"""Where an instance keeps its key: what an `Instance` needs of it, whoever holds it.

A key is anything with `public_key()` (an Ed25519 public key) and `sign(data)` (64 bytes over it), as cryptography's
Ed25519 private key has them. `KeyFile` keeps them in a file, which is the default. Another store keeps them where it
keeps keys (a KMS, say): its keys sign there, and the instance never holds them.

A store that processes share (a cluster's copies of one service) may have two more, so they are one holder of the key
to the engine: `next_number()`, the next number for the instance's requests, from one count for them all; and
`holding()`, a context manager held while one of them enrolls or replaces the key, the others waiting.
"""

from __future__ import annotations

from typing import Protocol

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


class SigningKey(Protocol):
    """A handle on one key held by a signer, for signing statements. Never the key itself."""

    def sign(self, data: bytes) -> bytes:
        """Return the 64-byte Ed25519 signature over `data`.

        Args:
            data: What is signed.
        """
        ...


class InstanceKey(SigningKey, Protocol):
    """An instance's key: one that signs, and says its public half."""

    def public_key(self) -> Ed25519PublicKey:
        """Return the key's public half."""
        ...


class InstanceKeys(Protocol):
    """A store of an instance's keys: its key, and the one a key replacement is moving to."""

    @property
    def name(self) -> str:
        """What the instance's requests are numbered under: one name, one holder of the key."""
        ...

    def key(self) -> InstanceKey:
        """Return the instance's key, made on first use."""
        ...

    def next_key(self) -> InstanceKey:
        """Return the key a replacement is moving to, made and kept before the engine is asked."""
        ...

    def has_next(self) -> bool:
        """Return whether a replacement is under way."""
        ...

    def promote(self) -> None:
        """Make the next key the instance's key: the replacement is done."""
        ...
