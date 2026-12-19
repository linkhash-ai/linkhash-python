"""Checking publications: many chains' newest anchors under one top hash, written to a public, append-only medium.

Once a top hash is written, no one, the chain key's holder included, can change those chains up to those anchors
unseen. This module holds what checking needs: a chain's entry, `proof_problem()` for its proof, and the 68 bytes
written to the medium. Making a publication isn't here; the format is section 4.3 of
specs/linkhash-linked-records.md, so anyone can make one.
"""

from __future__ import annotations

import hashlib

from .merkle import root_from_inclusion, verify_inclusion

__all__ = [
    "FIRST",
    "PAYLOAD_BYTES",
    "PROOF_SCHEMA",
    "TAG",
    "entry",
    "payload",
    "proof_problem",
    "read_payload",
]

PROOF_SCHEMA = "linkhash-publication-proof/1.0"
TAG = b"LHP1"  # what a payload starts with
FIRST = "genesis"  # what the first publication names as the one before it
_ENTRY = b"linkhash-publication-entry/1\n"
PAYLOAD_BYTES = len(TAG) + 32 + 32


def _sha256_text(digest: bytes) -> str:
    return "sha256:" + digest.hex()


def _digest(text: object) -> bytes | None:
    """The 32 bytes of a "sha256:<64 hex>" hash, or None for anything else."""
    if not isinstance(text, str) or not text.startswith("sha256:") or len(text) != 71:
        return None
    try:
        return bytes.fromhex(text[7:])
    except ValueError:
        return None


def entry(anchor_hash: str, blind: bytes) -> bytes:
    """Return one chain's entry in a publication: its newest anchor's hash mixed with the publication's blind.

    The blind is 32 random bytes, new for each publication, so a chain's neighbors can't be recognized from one
    publication to the next.

    Args:
        anchor_hash: The chain's newest anchor's hash, "sha256:" and hex.
        blind: The publication's blind, 32 random bytes.
    """
    return hashlib.sha256(_ENTRY + anchor_hash.encode("utf-8") + b"\n" + blind).digest()


def proof_problem(anchor: dict, proof: object) -> str | None:
    """Return what is wrong with a proof that this anchor is under the top hash it names, or None.

    It says nothing about whether that top hash was written anywhere; that is read from the medium. Never raises.

    Args:
        anchor: The anchor, as a dict.
        proof: The proof, as the publication record carries it.
    """
    if not isinstance(proof, dict) or proof.get("schemaVersion") != PROOF_SCHEMA:
        return f"not a publication proof ({PROOF_SCHEMA})"
    if proof.get("anchorId") != anchor.get("anchorId") or proof.get("anchorHash") != anchor.get("anchorHash"):
        return "it is for another anchor"
    top = _digest(proof.get("top"))
    try:
        blind = bytes.fromhex(proof["blind"])
        places = [
            (p["index"], p["size"], [bytes.fromhex(h) for h in p["path"]]) for p in (proof["inTenant"], proof["inAll"])
        ]
    except (KeyError, TypeError, ValueError):
        return "malformed publication proof"
    if (
        top is None
        or len(blind) != 32
        or not all(type(i) is int and type(n) is int and 0 <= i < n for i, n, _ in places)
    ):
        return "malformed publication proof"
    (index, size, path), (at, tenants, up) = places
    tenant_root = root_from_inclusion(entry(anchor["anchorHash"], blind), index, size, path)
    if tenant_root is None or not verify_inclusion(tenant_root, at, tenants, up, top):
        return "the anchor isn't under the top hash it names"
    return None


def payload(top: str, prev_top: str = FIRST) -> bytes:
    """Return the 68 bytes written to the medium: the tag, the top hash, and the previous publication's top hash.

    The first publication writes 32 zero bytes for the previous one. Raises ValueError for anything but sha256 hashes.

    Args:
        top: This publication's top hash, "sha256:" and hex.
        prev_top: The previous publication's top hash, or `FIRST` for the first.
    """
    now, before = _digest(top), bytes(32) if prev_top == FIRST else _digest(prev_top)
    if now is None or before is None:
        raise ValueError("a publication's top hash, and the one before it, are sha256:<64 hex>")
    return TAG + now + before


def read_payload(data: bytes) -> tuple[str, str] | None:
    """Read (top hash, previous top hash or "genesis") from what was written to the medium; None for anything else.

    Args:
        data: The bytes read from the medium.
    """
    if not isinstance(data, bytes | bytearray) or len(data) != PAYLOAD_BYTES or bytes(data[:4]) != TAG:
        return None
    before = bytes(data[36:])
    return _sha256_text(bytes(data[4:36])), FIRST if before == bytes(32) else _sha256_text(before)
