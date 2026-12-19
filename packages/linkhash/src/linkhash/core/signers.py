"""The keyed signer interface: keys held by name, used to sign but never handed out.

Whatever holds a key (this process's memory, a key management service, another party's service), code that signs
asks it for the key's public half and for signatures, never for the key itself. Keys are named as their user knows
them, such as "receipt" or a network's payer key. Each signs on one curve:

    "secp256k1"  EVM chains and Tempo. Signs a 32-byte digest; the signature is r || s || v (65 bytes, v 27 or 28,
                 low s); the public key is x || y (64 bytes).
    "ed25519"    Solana, TON, records and services' own keys. Signs the message itself; the signature is 64 bytes,
                 the public key 32.

A record signer (`linkhash.core.RecordSigner`) is the other interface: one key, `sign()` and `public_key()`. The method
names differ, so one object may be both, as `LocalSigner` is.
"""

from __future__ import annotations

from typing import Protocol

from .errors import LinkHashError

__all__ = [
    "CURVES",
    "ED25519",
    "SECP256K1",
    "KeyedSigner",
    "SignerRefused",
    "SignerUnavailable",
]

SECP256K1, ED25519 = "secp256k1", "ed25519"
CURVES = (SECP256K1, ED25519)


class SignerRefused(LinkHashError):
    """Raised when a signer can't use a key: it doesn't know the key, the curve differs, or its holder isn't set up."""


class SignerUnavailable(LinkHashError):
    """Raised when a key's holder didn't sign or decrypt, and trying again may work.

    The holder couldn't be reached, was throttling, refused this caller, or has the key disabled.
    """


class KeyedSigner(Protocol):
    """Holds keys by name and signs with them, never handing a key out.

    An implementation may also define `async asign_with(ref, curve, data, context)`, for a holder that takes a while
    to answer.

    Attributes:
        backend: What holds its keys, as one word, for example "local" or "aws-kms".
    """

    backend: str

    def backend_of(self, ref: str) -> str:
        """Return what holds a key, for example "local" or "aws-kms".

        Args:
            ref: The key's name.
        """
        ...

    def public_key_of(self, ref: str, curve: str) -> bytes:
        """Return the public half of a named key.

        Args:
            ref: The key's name.
            curve: "secp256k1" or "ed25519".

        Returns:
            For secp256k1, x || y (64 bytes). For ed25519, the 32-byte public key.
        """
        ...

    def sign_with(self, ref: str, curve: str, data: bytes, context: dict) -> bytes:
        """Sign with a named key.

        Args:
            ref: The key's name.
            curve: "secp256k1" or "ed25519".
            data: For secp256k1, a 32-byte digest. For ed25519, the message itself.
            context: What the signature is for, for the holder to record. For example `{"use": ...}`.

        Returns:
            For secp256k1, r || s || v (65 bytes). For ed25519, 64 bytes.
        """
        ...

    def secret(self, ref: str) -> str:
        """Return an API key the holder keeps, such as a card issuer's, for use in a request.

        Args:
            ref: The secret's name.
        """
        ...
