"""Anchors: signed Merkle roots that close windows of a chain (section 4.1 of specs/linkhash-linked-records.md).

An anchor holds the Merkle root of a window's record hashes, links to the anchor before it, and is signed by the
chain's key. A window an anchor covers can't lose a record, the last ones included, without the anchor showing it.
One record can be shown to be in a window with a short inclusion proof. Records after the newest anchor aren't
covered. The caller keeps anchors beside its records.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from .canonical import canonicalize, sha256_hex_prefixed
from .chain import GENESIS
from .ids import uuid7
from .key_lists import PublicKeys
from .merkle import inclusion_proof, root, verify_inclusion
from .signing import RecordSigner, checked_signature, verify_signature
from .times import now_rfc3339
from .verify import public_keys_by_fingerprint

__all__ = [
    "SCHEMA",
    "AnchorReport",
    "anchor",
    "anchor_hash",
    "check_anchors",
    "included",
    "prove_inclusion",
]

SCHEMA = "linkhash-anchor/1.0"
# A vault's countersignatures are over the anchor's hash, so they are kept outside it.
_UNHASHED = ("anchorHash", "signature", "countersignatures")


@dataclass(frozen=True, kw_only=True)
class AnchorReport:
    """What `check_anchors()` found.

    Attributes:
        ok: Whether every anchor holds.
        anchors: How many anchors were checked and hold.
        anchored: How many records the anchors cover.
        unanchored: How many records given no anchor covers: those after each chain's newest anchor, and chains
            with no anchor.
        error: What is wrong, or None.
        broken_at: The `anchorId` of the first anchor that doesn't hold, or None.
    """

    ok: bool
    anchors: int = 0
    anchored: int = 0
    unanchored: int = 0
    error: str | None = None
    broken_at: str | None = None


def _leaves(records: Sequence[dict]) -> list[bytes]:
    return [str(r["receiptHash"]).encode("utf-8") for r in records]


def anchor_hash(doc: dict) -> str:
    """Return the hash an anchor is signed over: its canonical form minus hash, signature and countersignatures.

    Args:
        doc: The anchor, as a dict.
    """
    return sha256_hex_prefixed(canonicalize({k: v for k, v in doc.items() if k not in _UNHASHED}))


def anchor(records: Sequence[dict], signer: RecordSigner, *, prev: dict | None = None, name: str | None = None) -> dict:
    """Make the anchor that closes a window of a chain's records.

    Args:
        records: The chain's records since the last anchor's window, in chain order.
        signer: The chain's key.
        prev: The anchor before this one, or None for a chain's first anchor.
        name: The agent's name, written beside the key's fingerprint.

    Returns:
        The signed anchor. Keep it beside the records.

    Raises:
        ValueError: The window is empty, or its records aren't consecutive.
        InvalidRecordSignature: The signer's signature doesn't verify against its own key.
    """
    if not records:
        raise ValueError("an anchor closes a window of at least one record")
    for before, after in zip(records, records[1:], strict=False):
        if after.get("prevReceiptHash") != before.get("receiptHash"):
            raise ValueError(
                f"the window's records aren't consecutive: {after.get('receiptId')} doesn't link to "
                f"{before.get('receiptId')}"
            )
    doc: dict = {
        "schemaVersion": SCHEMA,
        "anchorId": f"anch_{uuid7().hex}",
        "agent": {"name": name, "keyFingerprint": signer.fingerprint},
        "window": {
            "fromReceipt": records[0]["receiptId"],
            "toReceipt": records[-1]["receiptId"],
            "count": len(records),
            "closedAt": now_rfc3339(),
        },
        "root": root(_leaves(records)),
        "prevAnchorRoot": prev["root"] if prev is not None else GENESIS,
    }
    doc["anchorHash"] = anchor_hash(doc)
    doc["signature"] = checked_signature(signer, doc["anchorHash"].encode("utf-8"))
    return doc


def _own_problem(a: object, keys: Mapping) -> str | None:
    """What is wrong with one anchor by itself, or None: its form, its hash and its signature."""
    if not isinstance(a, dict) or a.get("schemaVersion") != SCHEMA:
        return f"not an anchor this verifier reads ({SCHEMA})"
    window, agent = a.get("window"), a.get("agent")
    if not isinstance(window, dict) or not isinstance(agent, dict):
        return "malformed anchor: it has a window and an agent"
    count = window.get("count")
    if (
        type(count) is not int
        or count < 1
        or not all(isinstance(window.get(k), str) for k in ("fromReceipt", "toReceipt"))
    ):
        return "malformed anchor: its window names its first and last record, and how many it covers"
    if not isinstance(a.get("root"), str) or not isinstance(a.get("prevAnchorRoot"), str):
        return "malformed anchor: root and prevAnchorRoot are hashes"
    try:
        hashed = anchor_hash(a)
    except (TypeError, ValueError, RecursionError):
        return "the anchor can't be canonicalized"
    if hashed != a.get("anchorHash"):
        return "anchorHash isn't the anchor's hash (it was edited)"
    key = keys.get(agent.get("keyFingerprint")) if isinstance(agent.get("keyFingerprint"), str) else None
    if key is None:
        return f"no public key given for {str(agent.get('keyFingerprint'))[:80]!r}"
    if not verify_signature(key, hashed.encode("utf-8"), a.get("signature")):
        return "invalid signature"
    return None


def _in_order(anchors: Sequence[dict], starts: frozenset = frozenset()) -> list[list[dict]] | tuple[str, str | None]:
    """The anchors as chains, each from the one linking to "genesis" (or to a root in starts: one checked before) on;
    or (error, anchorId) for a root two anchors link to, anchors that link in a circle, or an anchor whose
    predecessor isn't there."""
    after: dict[str, dict] = {}
    linked: set[str] = set()  # each root an anchor links to, those in starts too: a second one is a fork
    for a in anchors:
        before = a["prevAnchorRoot"]
        if before == GENESIS:  # each chain's first anchor: there may be several chains
            continue
        if before in linked:
            return "two anchors link to the same one before them (a fork)", a.get("anchorId")
        linked.add(before)
        if before not in starts:
            after[before] = a
    chains, reached = [], 0
    for first in (a for a in anchors if a["prevAnchorRoot"] == GENESIS or a["prevAnchorRoot"] in starts):
        chain, node, walked = [], first, set()
        while node is not None:
            if id(node) in walked:
                return "the anchors link in a circle (one links back to an anchor before it)", node.get("anchorId")
            walked.add(id(node))
            chain.append(node)
            node = after.get(node["root"])
        chains.append(chain)
        reached += len(chain)
    if reached != len(anchors):
        there = {id(a) for chain in chains for a in chain}
        lost = next(a for a in anchors if id(a) not in there)
        return "the anchor before it is missing (its prevAnchorRoot names none given)", lost.get("anchorId")
    return chains


def check_anchors(
    records: Iterable[dict], anchors: Iterable[dict], public_keys: PublicKeys, *, continue_from: Iterable[object] = ()
) -> AnchorReport:
    """Check anchors against the records they cover.

    Each anchor must be unedited, signed by a key given, and linked to the anchor before it. Its window's records
    must all be there, in chain order, under its root. A chain's first anchor starts at the chain's first record,
    and each next one right after the last. No record is covered twice. Run `verify()` on the records too: this
    doesn't check their own hashes, signatures or links. Never raises.

    Args:
        records: Every record kept, in any order.
        anchors: The anchors kept beside them, in any order.
        public_keys: The public keys the anchors may be signed with, as `verify()` takes them.
        continue_from: For records and anchors since an earlier check, what was recorded then: the root of each
            chain's newest anchor and the hash of the last record it covered. An anchor that links to one of those
            roots may come first.

    Returns:
        An `AnchorReport`.
    """
    earlier = frozenset(h for h in continue_from if isinstance(h, str) and h != GENESIS)
    keys = public_keys_by_fingerprint(public_keys)
    kept = [r for r in records if isinstance(r, dict)]
    given = list(anchors)
    by_id = {i: r for r in kept if isinstance(i := r.get("receiptId"), str)}
    following = {h: r for r in kept if isinstance(h := r.get("prevReceiptHash"), str)}
    counted: dict[str, int] = {"anchors": 0, "anchored": 0}
    already: set[str] = set()  # the hash of each record an anchor checked so far covers

    def broken(error: str, where: object) -> AnchorReport:
        return AnchorReport(
            ok=False,
            anchors=counted["anchors"],
            anchored=counted["anchored"],
            unanchored=len(kept) - counted["anchored"],
            error=error,
            broken_at=where if isinstance(where, str) else None,
        )

    for a in given:
        found = _own_problem(a, keys)
        if found:
            return broken(found, a.get("anchorId") if isinstance(a, dict) else None)
    chains = _in_order(given, earlier)
    if isinstance(chains, tuple):
        return broken(*chains)
    for chain in chains:
        last_hash = GENESIS if chain[0]["prevAnchorRoot"] == GENESIS else None  # None: a window since an earlier check
        for a in chain:
            window, where = a["window"], a.get("anchorId")
            node = by_id.get(window["fromReceipt"])
            if node is None:
                return broken(f"a record it covers is missing ({window['fromReceipt'][:80]!r})", where)
            follows = node.get("prevReceiptHash")
            if follows != last_hash if last_hash is not None else str(follows) not in earlier:
                return broken(
                    "its window doesn't start where the anchor before it ended (or at the chain's start)", where
                )
            covered = [node]
            while len(covered) < window["count"]:
                ended = node.get("receiptHash")
                node = following.get(ended) if isinstance(ended, str) else None
                if node is None:
                    return broken(
                        f"records it covers are missing: {len(covered)} of {window['count']} are there", where
                    )
                covered.append(node)
            if covered[-1].get("receiptId") != window["toReceipt"]:
                return broken("its window doesn't end at the record it names", where)
            if any(type(r.get("receiptHash")) is not str for r in covered) or root(_leaves(covered)) != a["root"]:
                return broken("its root isn't its window's (a record it covers was changed)", where)
            if not already.isdisjoint(r["receiptHash"] for r in covered):
                return broken("another anchor already covers its window's records", where)
            already.update(r["receiptHash"] for r in covered)
            last_hash = covered[-1]["receiptHash"]
            counted["anchors"] += 1
            counted["anchored"] += window["count"]
    return AnchorReport(
        ok=True, anchors=counted["anchors"], anchored=counted["anchored"], unanchored=len(kept) - counted["anchored"]
    )


def prove_inclusion(window: Sequence[dict], closing: dict, receipt_id: str) -> dict:
    """Make a proof that one record is in an anchored window.

    Someone given only the record, this proof, the anchor and the public key can check it with `included()`.

    Args:
        window: The records the anchor covers, in chain order.
        closing: The anchor.
        receipt_id: The `receiptId` of the record to prove.

    Returns:
        The proof: `{"receiptId", "receiptHash", "anchorId", "index", "size", "path"}`.

    Raises:
        LookupError: The record isn't in the window.
    """
    index = next((i for i, r in enumerate(window) if r.get("receiptId") == receipt_id), None)
    if index is None:
        raise LookupError(f"no record {receipt_id} in this window")
    return {
        "receiptId": receipt_id,
        "receiptHash": window[index]["receiptHash"],
        "anchorId": closing["anchorId"],
        "index": index,
        "size": len(window),
        "path": [h.hex() for h in inclusion_proof(index, _leaves(window))],
    }


def included(record: dict, proof: dict, closing: dict, public_keys: PublicKeys) -> bool:
    """Return whether a proof shows a record is in the window an anchor closes.

    The anchor must be unedited and signed by a key given, the proof must be for that anchor and this record's hash,
    and its path must lead to the anchor's root. Check the record's own hash and signature with
    `verify(..., links=False)`. Never raises.

    Args:
        record: The record.
        proof: The proof, as `prove_inclusion()` made it.
        closing: The anchor.
        public_keys: The public keys the anchor may be signed with.

    Returns:
        True if every check passes.
    """
    try:
        if _own_problem(closing, public_keys_by_fingerprint(public_keys)) is not None:
            return False
        if proof["anchorId"] != closing["anchorId"] or proof["size"] != closing["window"]["count"]:
            return False
        if proof["receiptHash"] != record["receiptHash"] or proof["receiptId"] != record.get("receiptId"):
            return False
        return verify_inclusion(
            str(record["receiptHash"]).encode("utf-8"),
            proof["index"],
            proof["size"],
            [bytes.fromhex(h) for h in proof["path"]],
            bytes.fromhex(closing["root"].split(":", 1)[1]),
        )
    except (KeyError, TypeError, ValueError, AttributeError, IndexError):
        return False
