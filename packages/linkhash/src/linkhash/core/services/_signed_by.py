"""Whether an Ed25519 signature is a public key's, over a text: what an instance checks before it sends a request
named by one key, where its store gives the key by name and may have replaced it while it signed."""

from __future__ import annotations

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


def signed_by(public_hex: str, signature: bytes, text: str) -> bool:
    """Return whether the signature is the key's, over the text's UTF-8 bytes.

    Args:
        public_hex: The public key, 32 bytes in hex.
        signature: The signature.
        text: What it is over.
    """
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_hex)).verify(signature, text.encode("utf-8"))
    except (InvalidSignature, ValueError):
        return False
    return True
