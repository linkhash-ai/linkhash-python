"""Publication records, and checking a run of them against a chain's anchors.

A publication record says where one publication is in its writer's run, its top hash and the previous one's, where
it was written, and this chain's proof that its anchor is under that top hash (None when the chain had no anchor yet).
The format is section 4.3 of specs/linkhash-linked-records.md:

    {"schemaVersion": "linkhash-publication/1.0", "position": 1, "top": "sha256:…", "prevTop": "genesis",
     "medium": "eip155:84532", "from": "0x…", "transaction": "0x…", "nonce": 0,
     "publishedAt": "2026-11-27T10:00:00.000Z", "proof": {…} or None}

This module reads nothing from the medium. Whether each top hash was written, by whom and when, and that no later
publication is withheld, is for the caller to read from the medium.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from .chain import is_hash
from .publications import FIRST, proof_problem

__all__ = [
    "SCHEMA",
    "PublicationsReport",
    "check_publications",
    "record_problem",
]

SCHEMA = "linkhash-publication/1.0"


@dataclass(frozen=True)
class PublicationsReport:
    """What `check_publications()` found.

    Attributes:
        ok: Whether every record holds.
        publications: How many records hold.
        proved: The `anchorId`s that a proof puts under a published top hash.
        error: What is wrong, or None.
        broken_at: "publication N" for the first record that doesn't hold, or None if its position can't be read.
    """

    ok: bool
    publications: int = 0
    proved: frozenset[str] = frozenset()
    error: str | None = None
    broken_at: str | None = None


def record_problem(record: object) -> str | None:
    """Return what is wrong with one publication record's form, or None. Never raises.

    Args:
        record: The publication record, as read.
    """
    if not isinstance(record, dict) or record.get("schemaVersion") != SCHEMA:
        return f"not a publication record ({SCHEMA})"
    position = record.get("position")
    if type(position) is not int or position < 1:
        return "malformed publication record: position is a whole number, from 1"
    if not is_hash(record.get("top")):
        return "malformed publication record: top is a hash (sha256:<64 hex>)"
    before = record.get("prevTop")
    if before != FIRST and not is_hash(before):
        return f'malformed publication record: prevTop is a hash, or "{FIRST}" for the first'
    nonce = record.get("nonce")
    if type(nonce) is not int or nonce != position - 1:
        return "malformed publication record: nonce is its position less one (the address writes nothing else)"
    if record.get("proof") is not None and not isinstance(record.get("proof"), dict):
        return "malformed publication record: proof is a publication proof, or null"
    return None


def check_publications(
    records: Iterable, anchors: Iterable, *, continue_from: Iterable[object] = ()
) -> PublicationsReport:
    """Check one chain's publication records against its anchors.

    The records must be well formed, with positions that run on with none missing or given twice, each naming the
    previous record's top hash. The first must be position 1 and name "genesis", unless `continue_from` allows a
    later start. Each proof must name one of the anchors given and show it under its record's top hash. Never raises.

    Args:
        records: The chain's publication records, in any order.
        anchors: The chain's anchors, already checked by `check_anchors()`.
        continue_from: For records since an earlier check, the newest top hash checked then. The first record given
            may then follow it.

    Returns:
        A `PublicationsReport`.
    """
    earlier = frozenset(h for h in continue_from if isinstance(h, str) and h != FIRST)
    by_id = {a["anchorId"]: a for a in anchors if isinstance(a, dict) and isinstance(a.get("anchorId"), str)}
    proved: set[str] = set()
    held = 0

    def broken(error: str, position: int | None = None) -> PublicationsReport:
        return PublicationsReport(
            ok=False,
            publications=held,
            proved=frozenset(proved),
            error=error,
            broken_at=f"publication {position}" if position is not None else None,
        )

    given = list(records)
    for n, record in enumerate(given, 1):
        found = record_problem(record)
        if found:
            position = record.get("position") if isinstance(record, dict) else None
            readable = type(position) is int and position >= 1
            return broken(
                found if readable else f"{found} (the record given at place {n})", position if readable else None
            )
    before: dict | None = None
    for record in sorted(given, key=lambda r: r["position"]):
        position = record["position"]
        if before is None:
            if position == 1 and record["prevTop"] != FIRST:
                return broken(f'the first publication names "{FIRST}" as the one before it', position)
            if position > 1 and record["prevTop"] not in earlier:
                return broken(
                    "the publications before it are missing (for those since an earlier check, give the top hash "
                    "recorded then in continue_from)",
                    position,
                )
        elif position == before["position"]:
            return broken("two records are given for this position", position)
        elif position != before["position"] + 1:
            return broken(f"publication {before['position'] + 1} is missing", position)
        elif record["prevTop"] != before["top"]:
            return broken("its prevTop isn't the top hash of the publication before it", position)
        proof = record["proof"]
        if proof is not None:
            if proof.get("top") != record["top"]:
                return broken("its proof is for another top hash than the record's", position)
            anchor = by_id.get(proof.get("anchorId")) if isinstance(proof.get("anchorId"), str) else None
            if anchor is None:
                return broken("its proof names an anchor that isn't among the anchors given", position)
            found = proof_problem(anchor, proof)
            if found:
                return broken(f"its proof doesn't hold: {found}", position)
            proved.add(anchor["anchorId"])
        held += 1
        before = record
    return PublicationsReport(ok=True, publications=held, proved=frozenset(proved))
