"""Checking a vault's countersignature: a statement signed with the vault's identity key, of one of three types.

- "vault.approved": the vault checked an intent against a verdict and authorized one action. It is on the decision
  it countersigns and names its `decisionId` and `actionHash`.
- "vault.settled": the vault checked the action as it landed on the rail. It is over the record's `receiptHash`, so
  it is kept beside the record, outside its hash.
- "vault.anchored": the vault saw this anchor of a chain, right after the one before it. It is over the anchor's
  `anchorHash`, kept beside the anchor.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from ..canonical import canonicalize, sha256_hex_prefixed
from ..signing import signature_bytes
from ._vault_keys import VaultKey, distinct

VERSION = "vault-countersignature/1"
APPROVED, SETTLED, ANCHORED = "vault.approved", "vault.settled", "vault.anchored"


def check_countersignature(
    found: object,
    vault_key: str,
    *,
    kind: str | None = None,
    decision_id: str | None = None,
    action_hash: str | None = None,
    receipt_hash: str | None = None,
    anchor_hash: str | None = None,
) -> str | None:
    """Check that a countersignature is a vault's, over what it is found on.

    Pass the identifiers of whatever the countersignature is found on; each one given must match.

    Args:
        found: The countersignature, `{"statement": {...}, "signature": ...}`.
        vault_key: The vault's identity key, as hex (as its GET /v1/identity gives it).
        kind: The statement's type where it is found: "vault.approved" on a decision, "vault.settled" beside a
            record, "vault.anchored" beside an anchor.
        decision_id: The `decisionId` of the decision it is on.
        action_hash: The `actionHash` of the decision it is on.
        receipt_hash: The `receiptHash` of the record it is beside.
        anchor_hash: The `anchorHash` of the anchor it is beside.

    Returns:
        What is wrong, or None when it holds.
    """
    if not isinstance(found, dict) or not isinstance(found.get("statement"), dict):
        return "not a countersignature"
    statement, signature = found["statement"], found.get("signature")
    if statement.get("v") != VERSION or statement.get("type") not in (APPROVED, SETTLED, ANCHORED):
        return "not a vault's countersignature"
    try:
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(vault_key))
        key.verify(signature_bytes(signature), sha256_hex_prefixed(canonicalize(statement)).encode())
    except (ValueError, TypeError, InvalidSignature):
        return "its signature isn't the vault's"
    if kind is not None and statement.get("type") != kind:
        return f"it is a {statement.get('type')} countersignature where a {kind} one belongs"
    over = (
        ("decisionId", decision_id),
        ("actionHash", action_hash),
        ("receiptHash", receipt_hash),
        ("anchorHash", anchor_hash),
    )
    for name, expected in over:
        if expected is not None and statement.get(name) != expected:
            return f"it is for another {name}"
    return None


def by_one_of(
    found: object,
    vaults: Iterable[str | VaultKey],
    *,
    evidenced_at: datetime | None = None,
    **over: str | None,
) -> str | None:
    """Check that one of the given vaults signed a countersignature, with a key that vouches for it.

    A countersignature that names its key is checked against that key only. One made before vaults named their key
    is checked against each key given.

    Args:
        found: The countersignature.
        vaults: The vaults' identity keys, each as hex or a `VaultKey` from a key history.
        evidenced_at: When what the countersignature answers was made, as dated by a third party's signature (for
            example a policy service's decision token, already checked). None if nothing dates it, in which case a
            retired or leaked key vouches for nothing.
        **over: What it must be over, as `check_countersignature()`'s keyword arguments.

    Returns:
        What is wrong, or None when it holds.

    Raises:
        ValueError: A vault key is given twice.
    """
    given = distinct(vaults)
    statement = found.get("statement") if isinstance(found, dict) else None
    named = statement.get("keyFingerprint") if isinstance(statement, dict) else None
    if isinstance(named, str):  # it names the key that signed it: that key, or none
        mine = [key for key in given if key.fingerprint == named]
        if not mine:
            return f"no vault key given (vaults) for {named[:80]!r}"
        return _by(found, mine[0], evidenced_at, over)
    problem = "no vault key given (vaults)"
    for key in given:  # one made before vaults named their key: any vault given may have signed it
        problem = _by(found, key, evidenced_at, over)
        if problem is None:
            return None
    return problem


UNDATED = "the vault's key that signed it {how}, and nothing but the agent dates it before then"


def undated(found: object, vaults: Iterable[str | VaultKey], **over: str | None) -> str | None:
    """Return why a countersignature should be left uncounted rather than refused, or None.

    That is the case when it is a valid countersignature by one of the given keys, but the key was retired or leaked
    and nothing but the agent dates what it answers. Anyone can remove a countersignature anyway, so a checker skips
    it instead of failing the record, and a vault's routine key rotation leaves honest records whole. A revoked key,
    a key not given, or a bad signature returns None: `by_one_of()` refuses those.

    Args:
        found: The countersignature.
        vaults: The vaults' identity keys, each as hex or a `VaultKey`.
        **over: What it must be over, as `check_countersignature()`'s keyword arguments.

    Returns:
        Why it is left uncounted, or None.

    Raises:
        ValueError: A vault key is given twice.
    """
    given = distinct(vaults)
    statement = found.get("statement") if isinstance(found, dict) else None
    named = statement.get("keyFingerprint") if isinstance(statement, dict) else None
    for key in given:
        if isinstance(named, str) and key.fingerprint != named:
            continue
        if key.revoked_at is not None or key.end is None:
            continue
        if check_countersignature(found, key.key, **over) is None:
            return UNDATED.format(how=key.end[1])
    return None


def _by(found: object, key: VaultKey, evidenced_at: datetime | None, over: dict) -> str | None:
    """Return what is wrong with `found` as this key's countersignature, including whether the key vouches for it."""
    wrong = check_countersignature(found, key.key, **over)
    if wrong is not None:
        return wrong
    return key.refuses(evidenced_at)
