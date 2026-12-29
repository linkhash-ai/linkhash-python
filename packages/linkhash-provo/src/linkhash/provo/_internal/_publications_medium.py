"""The result of reading publications from their medium, and the interface each medium's reader implements.

See the linked records spec, section 4.3 (specs/linkhash-linked-records.md). There is one reader per CAIP-2
namespace.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from linkhash.core.errors import LinkHashError


@dataclass(frozen=True, kw_only=True)
class Written:
    """What `check_written()` found.

    Attributes:
        ok: True when every publication was found as written and none is withheld.
        error: What is wrong, or None.
        unread: True when the node couldn't be read, so nothing is known to be wrong with the publications.
        broken_at: `"publication N"` for the first record not found as written; None when the problem isn't about
            one record.
        count: How many of the records given were found on the medium as they say.
        newest_at: The time of the block holding the newest one (RFC 3339, UTC), as the medium says it.
    """

    ok: bool
    error: str | None = None
    unread: bool = False
    broken_at: str | None = None
    count: int = 0
    newest_at: str | None = None


@dataclass
class Reading:
    """What a reader has found so far: how many records are on the medium as written, and the newest's block time."""

    count: int = 0
    newest_at: str | None = None


class NotAsWritten(LinkHashError):
    """The first problem a reader found, and the publication's position if it is about one.

    `check_written()` reports it in `Written`; it never escapes.
    """

    def __init__(self, error: str, position: int | None = None) -> None:
        super().__init__(error)
        self.error, self.position = error, position


# A medium's reader: read(records, medium, publisher, node, reading). The records are well formed, all on that medium,
# in the order written, with no position missing. It fills in reading.count and reading.newest_at and raises
# NotAsWritten for the first problem. Errors reaching the node (OSError, ValueError, an RPC error) are the caller's.
Reader = Callable[[list[dict], str, str, str, Reading], None]
