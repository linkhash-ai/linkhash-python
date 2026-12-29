"""Check a receipt's vault countersignatures against the vault keys the checker trusts.

There are two kinds, each a statement the vault signed. "vault.approved" sits on the decision whose payment the
vault authorized, inside the receipt's hash. "vault.settled" sits beside the receipt, outside its hash, over its
`receiptHash`: anyone can remove one, nobody can forge one. Where a vault couldn't countersign, an unsigned mark
says why; a mark is not a signature, so there is nothing to check.

A countersignature by a retired or leaked vault key counts only when a policy service's decision token dates what
it answers before then. The agent's own word (a local decision's token) dates nothing: such a countersignature is
left uncounted, and the receipt still holds. See sections 2.1 and 3.8 of the receipt spec
(specs/provo-receipt-format.md).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import UTC, datetime

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from linkhash.core.decision_tokens import read
from linkhash.core.engine_key_history import EngineKeyHistory, Issuers, issuer_keys
from linkhash.core.parse import dict_at
from linkhash.core.vault import VaultKey, by_one_of, distinct, undated, vault_key_history

from .tokens import intent_hash

__all__ = [
    "issued_at",
    "problem",
    "vault_keys",
]

SETTLED, APPROVED = "vault.settled", "vault.approved"


def vault_keys(keys: Iterable) -> tuple[VaultKey, ...]:
    """Return the vaults' identity keys as the checks take them.

    Args:
        keys: Each a hex key, an Ed25519 public key, a `VaultKey`, or a vault's key history as the vault's
            operator publishes it (`{"keys": [...]}`).

    Raises:
        ValueError: A key isn't a vault's public key (64 hex characters), or a key history is malformed.
    """
    found: list[VaultKey | str] = []
    for k in keys:
        if isinstance(k, dict):
            found.extend(vault_key_history(k))
        elif isinstance(k, VaultKey):
            found.append(k)
        else:
            found.append(k.public_bytes_raw().hex() if isinstance(k, Ed25519PublicKey) else k)  # checked by distinct()
    return distinct(found)


def _signed(found: object) -> bool:
    return isinstance(found, dict) and "statement" in found


def issued_at(decision: object) -> datetime | None:
    """Return the issue time (`iat`) a decision's token states, without checking its signature.

    To date a countersignature, use `dated_by_a_service()`.

    Args:
        decision: A decision, as a receipt's verdict holds it.

    Returns:
        The time, or None for a decision with no token, or a token with no time.
    """
    token = decision.get("decisionToken") if isinstance(decision, dict) else None
    try:
        iat = read(token)[1].get("iat") if isinstance(token, str) else None
    except ValueError:
        return None
    return _utc(iat)


def _utc(iat: object) -> datetime | None:
    """A token's `iat` as a time; None for what isn't whole seconds within the years a datetime holds."""
    if type(iat) is not int:
        return None
    try:
        return datetime.fromtimestamp(iat, UTC)
    except (OverflowError, OSError, ValueError):
        return None


def dated_by_a_service(receipt: dict, decision: object, issuers: Mapping) -> datetime | None:
    """Return when a policy service dates a decision: its token's `iat`, or None.

    The decision must be a policy service's (enforce or shadow, not local), and its token must be for this decision,
    this receipt's intent and offer, and verify against one of `issuers`. An `EngineKeyHistory` also holds each key
    to its history. A local decision's token is the agent's own word, so it gives None."""
    if not isinstance(decision, dict) or decision.get("policyMode") == "local" or not issuers:
        return None
    try:
        header, claims, signing_input, signature = read(decision.get("decisionToken"))
        bound = claims.get("decisionId") == decision.get("decisionId") and claims.get("intentHash") == intent_hash(
            receipt.get("intent"), receipt.get("offer")
        )
    except (TypeError, ValueError, RecursionError):
        return None
    iss, iat = claims.get("iss"), claims.get("iat")
    key = issuers.get(iss) if isinstance(iss, str) else None
    if header.get("alg") != "EdDSA" or not bound or key is None or type(iat) is not int:
        return None
    try:
        key.verify(signature, signing_input)
    except (InvalidSignature, ValueError, TypeError):
        return None
    if isinstance(issuers, EngineKeyHistory) and issuers.refuses_token(iss, iat, claims.get("exp")):
        return None
    return _utc(iat)


def _decided_at(receipt: dict, issuers: Mapping) -> datetime | None:
    """Return the latest time a policy service dates any of the receipt's decisions; this dates a settled payment."""
    decisions = dict_at(receipt, "verdict").get("decisions") or ()
    found = [t for d in decisions if (t := dated_by_a_service(receipt, d, issuers)) is not None]
    return max(found) if found else None


def _each(receipt: dict, vaults: Sequence[str | VaultKey], services: Mapping) -> Iterator[tuple[str, str, str]]:
    """Yield each signed countersignature on the receipt as (type, what is wrong or "", why uncounted or "")."""
    beside = receipt.get("countersignatures")
    if beside is not None and not isinstance(beside, list):
        yield SETTLED, "malformed receipt: countersignatures is a list", ""
        return
    for d in dict_at(receipt, "verdict").get("decisions") or ():
        approved = d.get("vaultCountersignature") if isinstance(d, dict) else None
        if not _signed(approved):
            continue
        try:
            action = intent_hash(receipt.get("intent"), receipt.get("offer"))
        except (TypeError, ValueError, RecursionError):
            yield APPROVED, "the receipt's intent and offer can't be canonicalized", ""
            return
        over = {"kind": APPROVED, "decision_id": d.get("decisionId"), "action_hash": action}
        wrong, why = _checked(approved, vaults, dated_by_a_service(receipt, d, services), over)
        named = str(d.get("decisionId"))[:80]
        yield APPROVED, wrong and f"the vault countersignature on decision {named!r}: {wrong}", why
    for c in beside or ():
        if _signed(c):
            said = c["statement"].get("type") if isinstance(c["statement"], dict) else None
            over = {"kind": SETTLED, "receipt_hash": receipt.get("receiptHash")}
            wrong, why = _checked(c, vaults, _decided_at(receipt, services), over)
            yield str(said), wrong and f"a countersignature beside the receipt: {wrong}", why


def _checked(found: object, vaults: Sequence[str | VaultKey], dated: datetime | None, over: dict) -> tuple[str, str]:
    """Return (what is wrong, why it is left uncounted), each "" for none.

    One signed by a retired or leaked key, with nothing but the agent to date it, is uncounted rather than wrong:
    it could be removed anyway."""
    wrong = by_one_of(found, vaults, evidenced_at=dated, **over)
    if not wrong:
        return "", ""
    why = undated(found, vaults, **over) if dated is None else None
    return ("", why) if why else (wrong, "")


def problem(receipt: dict, vaults: Sequence[str | VaultKey], issuers: Issuers | None = None) -> str | None:
    """Return what is wrong with the receipt's countersignatures, or None.

    Each signed one must be by one of `vaults`, over the decision it is on or over the receipt's hash. One that a
    retired or leaked key signed, and that nothing but the agent dates, is not a problem: see `uncounted()`.

    Args:
        receipt: The receipt.
        vaults: The trusted vault keys.
        issuers: The policy services' keys, whose decision tokens date what a retired or leaked vault key signed.
    """
    return next((wrong for _, wrong, _ in _each(receipt, vaults, issuer_keys(issuers)) if wrong), None)


def uncounted(receipt: dict, vaults: Sequence[str | VaultKey], issuers: Issuers | None = None) -> list[dict]:
    """Return the receipt's countersignatures left uncounted, each `{"of": receiptId, "type", "reason"}`.

    These are signed with a retired or leaked vault key, and nothing but the agent dates what they answer before
    then."""
    of = receipt.get("receiptId")
    return [
        {"of": of, "type": kind, "reason": why} for kind, _, why in _each(receipt, vaults, issuer_keys(issuers)) if why
    ]


def settled_by_a_vault(receipt: dict, vaults: Sequence[str | VaultKey] = (), issuers: Issuers | None = None) -> bool:
    """Return whether the receipt carries a signed "vault.settled" countersignature.

    With `vaults` given, it must also count: checked, and not left uncounted. Call `problem()` first."""
    if not vaults:
        return any(
            _signed(c) and isinstance(c["statement"], dict) and c["statement"].get("type") == SETTLED
            for c in receipt.get("countersignatures") or ()
            if isinstance(c, dict)
        )
    return any(
        kind == SETTLED and not wrong and not why for kind, wrong, why in _each(receipt, vaults, issuer_keys(issuers))
    )
