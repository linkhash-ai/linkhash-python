"""A policy engine's decision keys with their history, as the engine publishes them at GET /v1/jwks.

The answer lists every key the engine has signed decision tokens with, oldest first and the active key last, as
RFC 8037 OKP keys:

    {"keys": [{"kty": "OKP", "crv": "Ed25519", "x": "<base64url>", "kid": "ed25519:…", "use": "decisions",
               "status": "retired", "retiredAt": "…", "leakedFrom": "…"},
              {"kty": "OKP", "crv": "Ed25519", "x": "<base64url>", "kid": "ed25519:…", "use": "decisions",
               "status": "active"}]}

`engine_key_history()` reads that answer. `issuer_keys()` accepts any form a checker may give the issuers in.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import TypeGuard

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .engine_keys import EngineKey
from .signing import fingerprint_of
from .times import parse_rfc3339
from .webauthn import PublicKey

__all__ = [
    "ACTIVE",
    "DECISIONS",
    "RETIRED",
    "EngineKeyHistory",
    "Issuers",
    "engine_key_history",
    "issuer_keys",
]

DECISIONS = "decisions"  # the use of the keys that sign decision tokens, among those /v1/jwks publishes
ACTIVE, RETIRED = "active", "retired"

# What a checker may give as the issuers of the decision tokens in receipts.
type Issuers = (
    Mapping[str, PublicKey | EngineKey] | Iterable[PublicKey | EngineKey | Mapping | Sequence[PublicKey | EngineKey]]
)


class EngineKeyHistory(dict):
    """Public keys by fingerprint (`kid`), like plain keys, that also know each key's history.

    Args:
        keys: The keys, each an `EngineKey`.

    Raises:
        ValueError: A key is given twice.
    """

    def __init__(self, keys: Iterable[EngineKey] = ()) -> None:
        super().__init__()
        self._history: dict[str, EngineKey] = {}
        for key in keys:
            if key.kid in self._history:
                raise ValueError(f"the key {key.kid[:80]} is given twice as an issuer's")
            self[key.kid], self._history[key.kid] = key.key, key

    @property
    def history(self) -> tuple[EngineKey, ...]:
        """Every key, in the order given."""
        return tuple(self._history.values())

    def of(self, kid: object) -> EngineKey | None:
        """Return the key with this fingerprint, with its history, or None if it wasn't given."""
        return self._history.get(kid) if isinstance(kid, str) else None

    def refuses_token(self, kid: object, issued_at: object, expires_at: object) -> str | None:
        """Return why the key named `kid` doesn't vouch for a decision token it signed, or None.

        Also None for a key not given: a token with no key is refused where its key is looked up.
        """
        key = self.of(kid)
        return key.refuses_token(issued_at, expires_at) if key is not None else None


def engine_key_history(jwks: Mapping | Sequence) -> EngineKeyHistory:
    """Read a policy engine's decision keys, each with its history, from its GET /v1/jwks answer.

    Only keys whose `use` is `decisions` are read: keys of other uses, and a key that names no use, are left out. A
    key with no `status` is taken as active.

    Raises ValueError for a decision key that isn't an Ed25519 public key under its own fingerprint, a status other
    than active or retired, a retired key with no `retiredAt`, or a time that isn't RFC 3339.

    Args:
        jwks: The engine's `{"keys": [...]}` answer, or its list of keys.
    """
    entries = jwks.get("keys") if isinstance(jwks, Mapping) else jwks
    if not isinstance(entries, list | tuple):
        raise ValueError('an engine\'s key history is its /v1/jwks: {"keys": [{"kid", "x", "status", …}, …]}')
    if not all(isinstance(entry, Mapping) for entry in entries):
        raise ValueError("each key in an engine's key history is an object")
    return EngineKeyHistory(_entry(entry) for entry in entries if entry.get("use") == DECISIONS)


def issuer_keys(given: Issuers | None) -> EngineKeyHistory:
    """Return the issuers a receipt's decision tokens are checked against, as one `EngineKeyHistory`.

    Accepts an `EngineKeyHistory`, an engine's /v1/jwks answer, `EngineKey`s, or plain public keys (each alone, in
    lists, or by fingerprint). Plain keys have no history and check any token. None or nothing gives no issuers.

    Args:
        given: The issuers, in any of the forms above, or None.

    Raises:
        ValueError: A history is malformed, a key is given twice, or what is given holds no decision key (a JWKS
            whose keys are all of another use, say), which would leave the policy service check silently off.
    """
    if isinstance(given, EngineKeyHistory):
        return given
    if given is None:
        return EngineKeyHistory()
    if _is_jwks(given):
        found = engine_key_history(given)
    elif isinstance(given, Mapping):
        found = EngineKeyHistory(_as_engine_key(key, kid) for kid, key in given.items())
    else:
        given = list(given)
        found = EngineKeyHistory(_flattened(given))
    if given and not found:
        raise ValueError(
            'the issuers given hold no decision key (a JWKS\'s keys of use "decisions", or public keys), so the '
            "policy service check would be off: give the engine's decision keys"
        )
    return found


def _flattened(given: Iterable) -> Iterable[EngineKey]:
    """Each key given, in order: a history's keys in place of the history, a list's in place of the list."""
    for one in given:
        if _is_jwks(one):
            yield from engine_key_history(one).history
        elif isinstance(one, Sequence) and not isinstance(one, str | bytes):
            yield from _flattened(one)
        else:
            yield _as_engine_key(one)


def _as_engine_key(key: object, kid: object = None) -> EngineKey:
    """A key as the checks take it: an EngineKey as it is, a plain public key as one with no history, under the
    fingerprint it is given under (or its own)."""
    if isinstance(key, EngineKey):
        return key
    if not isinstance(key, Ed25519PublicKey | ec.EllipticCurvePublicKey):
        raise ValueError("an issuer's key is a public key, an EngineKey, or an engine's key history")
    return EngineKey(str(kid) if kid is not None else fingerprint_of(key), key)


def _is_jwks(given: object) -> TypeGuard[Mapping]:
    """Whether what was given is a /v1/jwks answer, not {fingerprint: key}."""
    return isinstance(given, Mapping) and isinstance(given.get("keys"), list | tuple)


def _entry(entry: Mapping) -> EngineKey:
    x, kid = entry.get("x"), entry.get("kid")
    key = _ed25519(x)
    if key is None or kid != fingerprint_of(key):
        raise ValueError("each key in an engine's key history is an Ed25519 public key (x) under its fingerprint (kid)")
    status = entry.get("status", ACTIVE)
    if status not in (ACTIVE, RETIRED):
        raise ValueError(f"a key's status in an engine's key history is active or retired, not {str(status)[:40]!r}")
    retired_at = _time(entry, "retiredAt")
    if status == RETIRED and retired_at is None:
        raise ValueError("a retired key in an engine's key history says when it was retired (retiredAt)")
    return EngineKey(fingerprint_of(key), key, retired_at if status == RETIRED else None, _time(entry, "leakedFrom"))


def _ed25519(x: object) -> Ed25519PublicKey | None:
    """The Ed25519 public key a JWK's x is, in base64url; None for what isn't one."""
    if not isinstance(x, str):
        return None
    try:
        return Ed25519PublicKey.from_public_bytes(base64.urlsafe_b64decode(x + "=" * (-len(x) % 4)))
    except (ValueError, binascii.Error):
        return None


def _time(entry: Mapping, name: str) -> datetime | None:
    said = entry.get(name)
    if said is None:
        return None
    try:
        return parse_rfc3339(said)
    except (TypeError, ValueError, AttributeError) as e:
        raise ValueError(f"{name} in an engine's key history is an RFC 3339 time") from e
