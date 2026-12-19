"""Identifiers: a prefix and a UUIDv7, so ids made later sort later."""

import os
import time
import uuid

__all__ = [
    "new_decision_id",
    "new_record_id",
    "uuid7",
]


def uuid7() -> uuid.UUID:
    """Return a new UUIDv7 (RFC 9562, section 5.7): 48 bits of Unix milliseconds, then random bits."""
    ms = time.time_ns() // 1_000_000
    rand = int.from_bytes(os.urandom(10), "big")  # 80 bits, 74 of them used
    val = (ms & ((1 << 48) - 1)) << 80
    val |= 0x7 << 76  # version
    val |= (rand >> 62 & 0xFFF) << 64  # rand_a
    val |= 0b10 << 62  # variant
    val |= rand & ((1 << 62) - 1)  # rand_b
    return uuid.UUID(int=val)


def new_record_id() -> str:
    """Return a new id for a linked record's `receiptId`: "rcpt_" and a UUIDv7, so later ids sort later."""
    return f"rcpt_{uuid7().hex}"


def new_decision_id() -> str:
    """Return a new id for one decision about an action: "dec_" and a UUIDv7."""
    return f"dec_{uuid7().hex}"
