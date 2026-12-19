"""A vault's identity keys over time, as whoever registered the vault publishes them, oldest first:

    {"keys": [{"key": "<hex>", "installedAt": "...", "retiredAt": "...", "leakedFrom": "..."},
              {"key": "<hex>", "installedAt": "..."}]}

A replaced key is retired; a revoked key (with "revokedAt") is good for nothing. A retired key vouches only for a
countersignature that a third party's signature dates before the retirement, or before `leakedFrom` if that is earlier.
The countersignature's own time doesn't count: whoever holds the key can write any time. A key given as plain hex has
no history and is good for any countersignature.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import KW_ONLY, dataclass
from datetime import datetime

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from ..times import parse_rfc3339


@dataclass(frozen=True)
class VaultKey:
    """One of a vault's identity keys, with its history.

    Attributes:
        key: The Ed25519 public key, as 64 hex characters.
        retired_at: When the key was retired, or None.
        revoked_at: When the key was revoked, or None. A revoked key vouches for nothing.
        leaked_from: The earliest time the key may have been taken, if it leaked, or None.
    """

    key: str
    _: KW_ONLY
    retired_at: datetime | None = None
    revoked_at: datetime | None = None
    leaked_from: datetime | None = None

    @property
    def fingerprint(self) -> str | None:
        """The key's fingerprint, as a countersignature names it; None for what isn't an Ed25519 public key."""
        from ..signing import fingerprint_of

        try:
            return fingerprint_of(Ed25519PublicKey.from_public_bytes(bytes.fromhex(self.key)))
        except (ValueError, TypeError):
            return None

    @property
    def end(self) -> tuple[datetime, str] | None:
        """When the key stopped vouching, and how ("leaked" or "was retired"): the earlier of its retirement and
        `leaked_from`, since a key retired and then leaked is no better than one only retired. None for a current
        key. A revoked key vouches for nothing at all, whatever this says."""
        ends = [(at, how) for at, how in ((self.leaked_from, "leaked"), (self.retired_at, "was retired")) if at]
        return min(ends, key=lambda end: end[0]) if ends else None

    def refuses(self, evidenced_at: datetime | None = None) -> str | None:
        """Return why this key doesn't vouch for a countersignature it made, or None if it does.

        A current key vouches for any. A retired or leaked key vouches only when `evidenced_at` is before the earlier
        of its retirement and `leaked_from`. A revoked key vouches for none.

        Args:
            evidenced_at: When what the countersignature answers was made, as a third party's signature dates it.
                None when nothing but the signer's own word dates it.

        Returns:
            Why the key doesn't vouch for it, or None.
        """
        if self.revoked_at is not None:
            return "the vault's key that signed it was revoked"
        if self.end is None:
            return None
        until, how = self.end
        if evidenced_at is None:
            return f"the vault's key that signed it {how}, and nothing but its own word dates it before then"
        if evidenced_at >= until:
            return f"what it answers is dated after the vault's key that signed it {how}"
        return None


def as_vault_key(given: str | VaultKey) -> VaultKey:
    """Return a key as the checks take it: a VaultKey as it is, plain hex as a key with no history.

    Raises:
        ValueError: Plain hex that isn't a public key, 64 hex characters (a fingerprint, or base64, given by mistake):
            taken, it would check nothing.
    """
    if isinstance(given, VaultKey):
        return given
    if not isinstance(given, str) or len(given) != 64 or VaultKey(given).fingerprint is None:
        raise ValueError(
            f"{str(given)[:80]!r} isn't a vault's identity key: give its public key, 64 hex characters, or its key "
            "history"
        )
    return VaultKey(given.lower())


def distinct(keys: Iterable[str | VaultKey]) -> tuple[VaultKey, ...]:
    """Return the keys as the checks take them, checking that each is given once.

    Args:
        keys: Vault identity keys, each as hex or a `VaultKey`.

    Returns:
        Each key as a `VaultKey`, in the order given.

    Raises:
        ValueError: A key isn't one (`as_vault_key`), or is given twice, for example plain and in a history. Which
            entry holds would otherwise depend on the order given.
    """
    found: dict[str, VaultKey] = {}
    for given in keys:
        key = as_vault_key(given)
        name = key.key.lower()
        if name in found:
            raise ValueError(f"the vault key {name[:80]} is given twice (vaults): give it once, with its history")
        found[name] = key
    return tuple(found.values())


def vault_key_history(history: dict | list | tuple) -> tuple[VaultKey, ...]:
    """Read a vault's key history as it is published.

    Args:
        history: The published history, `{"keys": [...]}`, or its list alone.

    Returns:
        Every key in the history, in order.

    Raises:
        ValueError: The history is malformed, a key isn't 64 hex characters, or a time isn't RFC 3339.
    """
    entries = history.get("keys") if isinstance(history, dict) else history
    if not isinstance(entries, list | tuple):
        raise ValueError('a vault\'s key history is {"keys": [{"key", "retiredAt"?, "revokedAt"?}, …]}')
    return tuple(_entry(entry) for entry in entries)


def _entry(entry: object) -> VaultKey:
    if not isinstance(entry, dict):
        raise ValueError("each key in a vault's key history is an object")
    key = entry.get("key")
    if not isinstance(key, str) or len(key) != 64 or VaultKey(key).fingerprint is None:
        raise ValueError("each key in a vault's key history is its public key, 64 hex characters")
    return VaultKey(
        key.lower(),
        retired_at=_time(entry, "retiredAt"),
        revoked_at=_time(entry, "revokedAt"),
        leaked_from=_time(entry, "leakedFrom"),
    )


def _time(entry: dict, name: str) -> datetime | None:
    said = entry.get(name)
    if said is None:
        return None
    try:
        return parse_rfc3339(said)
    except (TypeError, ValueError) as e:
        raise ValueError(f"{name} in a vault's key history is an RFC 3339 time") from e
