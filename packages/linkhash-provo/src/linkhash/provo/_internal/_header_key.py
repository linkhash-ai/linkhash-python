"""A payment's idempotency key as an HTTP header can carry it."""

from __future__ import annotations

import hashlib


def header_key(key: str) -> str:
    """Return `key` as it is when a header can hold it: printable ASCII, with no space at either end.

    Any other key gives `provo_` and its SHA-256, the same for every try of the payment. The caller cuts the header to
    the length its rail takes.
    """
    if key.isascii() and key.isprintable() and key == key.strip():
        return key
    return "provo_" + hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest()
