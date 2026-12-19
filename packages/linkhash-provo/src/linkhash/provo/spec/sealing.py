"""Seal a payment receipt: link it to the one before it, hash it, and sign it.

`link()` does the same without signing, for a payment made on an event loop that signs once its block has ended.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from linkhash.core.chain import link as link_record
from linkhash.core.chain import seal as seal_record

if TYPE_CHECKING:
    from linkhash.core.signing import RecordSigner

__all__ = [
    "seal",
]


def _named(body: dict, signer: RecordSigner) -> None:
    agent = body.get("agent")
    named = agent.get("keyFingerprint") if isinstance(agent, dict) else None
    if named is not None and named != signer.fingerprint:
        raise ValueError("the receipt names a different key than its signer's (agent.keyFingerprint)")


def seal(body: dict, prev_hash: str | None, signer: RecordSigner) -> dict:
    """Link a receipt body after `prev_hash`, hash it, and sign it.

    Args:
        body: The unsigned receipt body.
        prev_hash: The hash of the chain's newest receipt, or None to start a chain.
        signer: The receipt signer. Its key must be the one the receipt names in `agent.keyFingerprint`, or the
            receipt would never verify.

    Returns:
        The signed receipt.

    Raises:
        ValueError: The receipt names a different key.
    """
    _named(body, signer)
    return seal_record(body, prev_hash, signer)


def link(body: dict, prev_hash: str | None, signer: RecordSigner) -> dict:
    """Return the receipt linked and hashed, to be signed by `signer` afterward."""
    _named(body, signer)
    return link_record(body, prev_hash)
