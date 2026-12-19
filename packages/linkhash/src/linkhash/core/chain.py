"""Link a record to the one before it, hash it and sign it, whatever the record's type.

This is section 2, steps 3 to 5, of the receipt format spec (specs/provo-receipt-format.md). The caller keeps the
records and passes the newest record's hash to the next `seal()`.
"""

import re

from .canonical import canonicalize, sha256_hex_prefixed
from .signing import RecordSigner, checked_signature

__all__ = [
    "GENESIS",
    "LINK_FIELDS",
    "UNSEALED",
    "check_prev_hash",
    "is_hash",
    "link",
    "record_hash",
    "seal",
]

GENESIS = "genesis"
LINK_FIELDS = ("prevReceiptHash", "receiptHash", "signature")
# Fields added to a record after it is sealed, so never part of its hash: other parties' countersignatures over that
# hash, such as a vault's (section 2.1 of the receipt spec). Anyone can remove one, but no one can forge one.
UNSEALED = ("countersignatures",)
_HASH = re.compile(r"sha256:[0-9a-f]{64}")


def is_hash(value: object) -> bool:
    """Return whether a value is a record hash: "sha256:" and 64 lowercase hex digits.

    Args:
        value: Any value.

    Returns:
        True if `value` is a string in the form of a `receiptHash`.
    """
    return isinstance(value, str) and _HASH.fullmatch(value) is not None


def check_prev_hash(prev_hash: object) -> None:
    """Check a `prev_hash` argument before anything is sealed with it.

    Catching a bad value here fails the call, rather than sealing a record whose link breaks at verification.

    Args:
        prev_hash: The previous record's `receiptHash`, or None for a chain's first record.

    Raises:
        ValueError: `prev_hash` is neither None nor a record hash.
    """
    if prev_hash is not None and not is_hash(prev_hash):
        raise ValueError('prev_hash must be a receiptHash ("sha256:<64 hex>"), or None for the first receipt')


def link(body: dict, prev_hash: str | None) -> dict:
    """Return `body` linked to `prev_hash` and hashed, but not signed yet.

    For a caller that signs later, somewhere it can wait for the key. The hash is what the next record links to,
    whether or not this one is signed yet.

    Args:
        body: The record's body, without link fields.
        prev_hash: The previous record's `receiptHash`, or None for a chain's first record.
    """
    record = {k: v for k, v in body.items() if k not in LINK_FIELDS and k not in UNSEALED}
    check_prev_hash(prev_hash)
    record["prevReceiptHash"] = prev_hash or GENESIS
    record["receiptHash"] = sha256_hex_prefixed(canonicalize(record))
    return record


def seal(body: dict, prev_hash: str | None, signer: RecordSigner, *, named_key: str | None = None) -> dict:
    """Link a record to the one before it, hash it and sign it.

    Sets `prevReceiptHash` to `prev_hash` (or "genesis" for a chain's first record), then `receiptHash` over
    everything but itself, the signature and the `UNSEALED` fields, then `signature` over that hash.

    Args:
        body: The record's fields. Any link fields or unsealed fields in it are replaced or dropped.
        prev_hash: The `receiptHash` of the chain's newest record, or None to start a chain.
        signer: The signer whose key seals the record.
        named_key: The key fingerprint the record itself names as its sealing key, if its type names one. It must
            be the signer's, because a record naming another key would never verify.

    Returns:
        A new dict: the sealed record.

    Raises:
        ValueError: `prev_hash` isn't a record hash, `named_key` isn't the signer's, or the body can't be
            canonicalized.
        TypeError: The body holds a value JSON can't carry, such as a float.
    """
    if named_key is not None and named_key != signer.fingerprint:
        raise ValueError("the record names a different key than its signer's")
    record = link(body, prev_hash)
    record["signature"] = checked_signature(signer, record["receiptHash"].encode("utf-8"))
    return record


def record_hash(record: dict) -> str:
    """Return the `receiptHash` a sealed record should carry.

    The hash covers everything but `receiptHash`, `signature` and the fields added after sealing (`UNSEALED`).

    Args:
        record: A sealed record.

    Returns:
        The hash, as "sha256:" and 64 hex digits.

    Raises:
        TypeError: The record holds a value JSON can't carry, such as a float.
        ValueError: The record holds a value canonical JSON refuses, such as an integer beyond 2**53 - 1.
    """
    return sha256_hex_prefixed(
        canonicalize({k: v for k, v in record.items() if k not in ("receiptHash", "signature") and k not in UNSEALED})
    )
