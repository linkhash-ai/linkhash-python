"""Statements as the policy engine records them: what an instance says of itself (that it enrolls, that it replaces its
key), made and signed on the agent's side with the key it is about."""

from __future__ import annotations

import os
from datetime import UTC, datetime

from linkhash.core import canonicalize, sha256_hex_prefixed

from ._instance_keys import SigningKey

VERSION = "policy-trail/1"


def statement(type_: str, body: dict, ledger: str, now: datetime | None = None) -> dict:
    """Return a statement of this type, for the ledger it is recorded in, dated now.

    Args:
        type_: The statement's type, such as `instance.enrolled`.
        body: What it says.
        ledger: The ledger it is recorded in, such as `group:research`.
        now: The time it is dated with; the clock's when None.
    """
    made = (now or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return {
        "v": VERSION,
        "type": type_,
        "ledger": ledger,
        "nonce": os.urandom(8).hex(),
        "createdAt": made,
        "body": body,
    }


def digest(made: dict) -> str:
    """Return what is signed of a statement: the SHA-256 of its canonical form (RFC 8785), as `sha256:<hex>`.

    Args:
        made: The statement.
    """
    return sha256_hex_prefixed(canonicalize(made))


def sign_text(key: SigningKey, text: str) -> str:
    """Return an Ed25519 signature over the text's UTF-8 bytes, as `ed25519:<hex>`.

    Args:
        key: The key that signs.
        text: What it signs.
    """
    return "ed25519:" + key.sign(text.encode("utf-8")).hex()


def sign(key: SigningKey, made: dict) -> str:
    """Return a key's signature on a statement: over its digest.

    Args:
        key: The key that signs.
        made: The statement.
    """
    return sign_text(key, digest(made))
