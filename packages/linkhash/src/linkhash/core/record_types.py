"""The protocol a kind of linked record implements so that `verify()` can check it.

Every linked record carries the same link fields. Everything else belongs to its type: which key sealed it, which
fields it must have, and what must hold inside one record and from one record to the next. See section 3 of
specs/linkhash-linked-records.md.
"""

from collections.abc import Mapping, Sequence
from typing import Protocol, runtime_checkable

__all__ = [
    "RecordType",
]


@runtime_checkable
class RecordType(Protocol):
    """A kind of linked record, as `verify()` reads it.

    `verify()` reads each record with the type whose `schema` equals the record's `schemaVersion`. Every method gets
    untrusted input and must return a problem rather than raise.
    """

    @property
    def schema(self) -> str:
        """The `schemaVersion` of the records this type reads, for example "prf/1.0"."""
        ...

    def key_fingerprint(self, record: dict) -> object:
        """Return the fingerprint of the key the record names as its sealing key.

        Args:
            record: One record of this type.

        Returns:
            The fingerprint as the record holds it. `shape()` checks that it is a string.
        """
        ...

    def shape(self, record: dict) -> str | None:
        """Check the fields read before the record's hash is checked, such as the key fingerprint.

        Args:
            record: One record of this type, not yet checked.

        Returns:
            What is wrong, or None.
        """
        ...

    def check(self, record: dict, keys: Mapping) -> str | None:
        """Check one record whose hash and signature hold.

        Args:
            record: One record of this type.
            keys: Every public key the verifier was given, by fingerprint.

        Returns:
            What is wrong, or None.
        """
        ...

    def check_chain(self, records: Sequence[dict]) -> tuple[str, str | None] | None:
        """Check what must hold from one of this type's records to the next.

        Args:
            records: This type's records from one chain, in chain order.

        Returns:
            A pair of the problem and the `receiptId` where it is, or None.
        """
        ...
