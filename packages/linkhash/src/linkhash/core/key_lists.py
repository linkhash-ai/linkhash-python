"""The public keys a verifier is given, grouped by identity (section 4.2 of specs/linkhash-linked-records.md).

A chain belongs to one identity, such as an agent or a service, which may have had several keys over time. How the
keys are given tells the verifier which keys belong together:

    verify(records, [key])                       # one identity, one key
    verify(records, [[old, new], other])         # one identity whose key changed, and another identity

A key given alone is an identity of its own. Keys given together in a list are one identity's, oldest first. Every
record of a chain must be signed by one identity's keys, and once a later key has signed, an earlier one may not sign
again in that chain. No record names a successor key: the caller says which keys belong together.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

from .signing import fingerprint_of
from .webauthn import PublicKey

__all__ = [
    "Keys",
    "PublicKeys",
    "keys_given",
]

# The public keys a verifier may be given: {fingerprint: public key}, or the keys themselves, each alone or, for one
# identity's keys in the order it used them, in a list or a tuple.
type PublicKeys = Mapping[str, PublicKey] | Iterable[PublicKey | Sequence[PublicKey]]


class Keys(dict):
    """Public keys by fingerprint, with each key's identity and its place among that identity's keys."""

    def __init__(self, keys: Mapping | None = None, places: Mapping | None = None) -> None:
        super().__init__(keys or {})
        self._places: dict = dict(places or {})

    def identity(self, fingerprint: object) -> object:
        """Return a token for the key's identity, the same for each of its keys; None for a key not given."""
        place = self._place(fingerprint)
        return place[0] if place is not None else None

    def place(self, fingerprint: object) -> int:
        """A key's place among its identity's keys, 0 for the first; -1 for a key not given."""
        place = self._place(fingerprint)
        return place[1] if place is not None else -1

    def replaced(self, fingerprint: object) -> bool:
        """Whether the key was replaced: a later key of its identity is given."""
        place = self._place(fingerprint)
        return place is not None and any(n == place[0] and at > place[1] for n, at in self._places.values())

    def same_identity(self, a: object, b: object) -> bool:
        """Whether both are keys given, of one identity."""
        first, second = self._place(a), self._place(b)
        return first is not None and second is not None and first[0] == second[0]

    def _place(self, fingerprint: object) -> tuple[int, int] | None:
        """(identity, place) of a key given; None for anything else, such as a record's hostile list or object."""
        return self._places.get(fingerprint) if isinstance(fingerprint, str) else None


def keys_given(public_keys: PublicKeys) -> Keys:
    """Return the keys as a verifier holds them.

    `public_keys` holds keys each alone (an identity of its own) or in lists (one identity's keys, oldest first), or
    is a dict of fingerprint to key (each its own identity), or is a `Keys` already. Raises ValueError for a key given
    twice.

    Args:
        public_keys: The keys, in any of the forms above.
    """
    if isinstance(public_keys, Keys):
        return public_keys
    if isinstance(public_keys, Mapping):
        return Keys(public_keys, {fp: (n, 0) for n, fp in enumerate(public_keys)})
    keys, places = {}, {}
    for n, given in enumerate(public_keys):
        for place, key in enumerate(given if isinstance(given, Sequence) else [given]):
            fingerprint = fingerprint_of(key)
            if fingerprint in places:
                raise ValueError(f"the key {fingerprint} is given twice: each key is one identity's, at one place")
            keys[fingerprint], places[fingerprint] = key, (n, place)
    return Keys(keys, places)
