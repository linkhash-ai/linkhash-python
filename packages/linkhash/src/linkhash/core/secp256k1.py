"""Signing with a secp256k1 key held in this process, for EVM chains and Tempo.

It needs eth-keys, imported only when such a key is used, so the core itself depends on cryptography alone.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from eth_keys.datatypes import PrivateKey

__all__ = [
    "INSTALL",
    "public_key",
    "sign_digest",
]

INSTALL = 'a secp256k1 key needs eth-keys: pip install "linkhash[secp256k1]"'


def _key(private: bytes) -> PrivateKey:
    try:
        from eth_keys.datatypes import PrivateKey
    except ImportError as e:
        raise ImportError(INSTALL) from e
    return PrivateKey(private)


def public_key(private: bytes) -> bytes:
    """Return the public key as x || y, 64 bytes.

    Args:
        private: The 32-byte private key.
    """
    return _key(private).public_key.to_bytes()


def sign_digest(private: bytes, digest: bytes) -> bytes:
    """Sign a 32-byte digest, returning r || s || v (65 bytes, v 27 or 28).

    Args:
        private: The 32-byte private key.
        digest: The 32-byte digest to sign.
    """
    if len(digest) != 32:
        raise ValueError("a secp256k1 signature is over a 32-byte digest")
    v, r, s = _key(private).sign_msg_hash(digest).vrs
    return r.to_bytes(32, "big") + s.to_bytes(32, "big") + bytes([v + 27])
