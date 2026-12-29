"""A receipt's size limit: at most 64 KiB in canonical form. Over it, the rail's detail goes behind its hash.

The receipt then carries `{"omitted": "receipt_size_limit", "sha256": "sha256:<hex>", "bytes": <n>}` in
`railDetail`: the SHA-256 of the detail's canonical (RFC 8785) form, and its size. Whoever keeps the full detail can
show it later, and anyone can hash it again to check it.
"""

import hashlib

from linkhash.core.canonical import canonicalize
from linkhash.core.chain import UNSEALED
from linkhash.core.errors import LinkHashError

MAX_CANONICAL_BYTES = 64 * 1024
_ROOM = 512  # what sealing adds: the link, the hash and the signature
_MAX_MESSAGE = 512  # an error's message is cut to this, over the limit
OMITTED = "receipt_size_limit"


class ReceiptTooLarge(LinkHashError, ValueError):
    """Raised when a receipt is over 64 KiB in canonical form even with its rail detail behind its hash."""


def problem(receipt: dict) -> str | None:
    """Return why a receipt is over the limit, or None.

    What others added beside it since it was signed, such as a vault's countersignature, isn't counted."""
    if len(canonicalize({k: v for k, v in receipt.items() if k not in UNSEALED})) <= MAX_CANONICAL_BYTES:
        return None
    return "malformed receipt: over 64 KiB in canonical form (PRF §3.1)"


def reference(detail: dict) -> dict:
    """Return what a receipt carries in place of the rail's detail: its hash and its size."""
    canonical = canonicalize(detail)
    return {"omitted": OMITTED, "sha256": "sha256:" + hashlib.sha256(canonical).hexdigest(), "bytes": len(canonical)}


def fitted(body: dict) -> tuple[dict, dict | None]:
    """Return (the body within the limit, the `railDetail` it now names by hash alone or None).

    Money may have moved, so a receipt is shrunk, never dropped: the detail goes behind its hash, and an error's
    message is cut.

    Raises:
        ReceiptTooLarge: It is still over the limit.
    """
    if len(canonicalize(body)) <= MAX_CANONICAL_BYTES - _ROOM:
        return body, None
    full = body.get("railDetail")
    if isinstance(full, dict):
        body["railDetail"] = reference(full)
    error = body["outcome"].get("error") or {}
    if error.get("message"):
        error["message"] = error["message"][:_MAX_MESSAGE]
    if len(canonicalize(body)) > MAX_CANONICAL_BYTES - _ROOM:
        raise ReceiptTooLarge("receipt exceeds 64 KiB canonical size")
    return body, full if isinstance(full, dict) else None
