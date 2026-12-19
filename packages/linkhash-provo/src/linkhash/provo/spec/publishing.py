"""Check a chain's publication records, and count the receipts they cover.

A publication puts a chain's newest anchor under a top hash written to a public medium, so nobody, the receipt key's
holder included, can change the chain up to that anchor unseen. A receipt is published when its chain's newest
published anchor covers it. Whether the top hashes were actually written is read from the medium by
`provo.check_written()`. See section 8.5 of the receipt spec (specs/provo-receipt-format.md).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from linkhash.core.publication_records import check_publications

__all__ = [
    "PublishedReport",
    "check",
]


@dataclass(frozen=True)
class PublishedReport:
    """What `check()` found.

    Attributes:
        publications: How many records hold.
        published: The receipts under each chain's newest published anchor.
        broken_at: "publication N" for the first record that doesn't hold.
    """

    ok: bool
    publications: int = 0
    published: int = 0
    error: str | None = None
    broken_at: str | None = None


def _covered(anchors: Sequence[dict], proved: frozenset) -> int:
    """How many receipts the published anchors cover: each one's window, and the windows of the anchors before it."""
    by_root = {a["root"]: a for a in anchors}
    under: dict[int, int] = {}
    for a in anchors:
        node = a if isinstance(a.get("anchorId"), str) and a["anchorId"] in proved else None
        while node is not None and id(node) not in under:
            under[id(node)] = node["window"]["count"]
            node = by_root.get(node["prevAnchorRoot"])
    return sum(under.values())


def check(anchors: Sequence[dict], publications: Sequence, continue_from: Iterable[object] = ()) -> PublishedReport:
    """Check the publication records as `linkhash.core` does, and count the receipts they cover.

    Never raises on hostile records.

    Args:
        anchors: The chain's anchors, already checked against its receipts.
        publications: The publication records.
        continue_from: The top hash of the newest publication checked before, for records since then.
    """
    found = check_publications(publications, anchors, continue_from=continue_from)
    return PublishedReport(
        ok=found.ok,
        publications=found.publications,
        published=_covered(anchors, frozenset(found.proved)),
        error=found.error,
        broken_at=found.broken_at,
    )
