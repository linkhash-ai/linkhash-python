"""Public keys as PEM text, the form a key is shared in: read one from a file or from its text, and write one."""

from __future__ import annotations

import os
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

__all__ = [
    "load_public_key",
    "public_key_pem",
]

_BEGIN = "-----BEGIN"


def load_public_key(path_or_pem: str | os.PathLike[str] | bytes) -> Ed25519PublicKey:
    """Read an Ed25519 public key, such as an agent's receipt key, from a PEM file or from PEM text.

    Args:
        path_or_pem: The file's path, or the PEM text itself, as `public_key_pem()` writes it. Text that starts
            with "-----BEGIN" is read as PEM, and anything else as a path.

    Returns:
        The key, to give `verify()`.

    Raises:
        ValueError: The file can't be read, or what it holds isn't an Ed25519 public key in PEM.
    """
    if isinstance(path_or_pem, bytes):
        pem, where = path_or_pem, "the PEM given"
    elif isinstance(path_or_pem, str) and path_or_pem.lstrip().startswith(_BEGIN):
        pem, where = path_or_pem.encode(), "the PEM given"
    else:
        path = Path(path_or_pem).expanduser()
        try:
            pem = path.read_bytes()
        except OSError as e:
            raise ValueError(f"can't read the public key {path}: {e.strerror or e}") from e
        where = str(path)
    try:
        key = serialization.load_pem_public_key(pem.strip())
    except ValueError as e:
        raise ValueError(f"{where} isn't a PEM public key") from e
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError(f"{where} isn't an Ed25519 public key (records are signed with Ed25519)")
    return key


def public_key_pem(public_key: Ed25519PublicKey) -> str:
    """A public key as PEM text, the form to share it in: what `load_public_key()` and `provo verify` read.

    Args:
        public_key: The key, such as `signer.public_key()`.

    Returns:
        The key as PEM (SubjectPublicKeyInfo), ending in a line break.
    """
    pem = public_key.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    return pem.decode("ascii")
