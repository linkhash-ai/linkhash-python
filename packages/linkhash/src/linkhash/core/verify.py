"""Verify linked records with only public keys (section 4 of specs/linkhash-linked-records.md)."""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Protocol, TypeGuard

from .chain import GENESIS, record_hash
from .errors import LinkHashError
from .key_lists import Keys, PublicKeys, keys_given
from .parse import dict_at, parse_record
from .record_types import RecordType
from .signing import verify_signature

__all__ = [
    "ChainChecks",
    "Report",
    "public_keys_by_fingerprint",
    "verify",
]


@dataclass(frozen=True, kw_only=True)
class Report:
    """What `verify()` found.

    Attributes:
        ok: Whether every check held.
        count: How many records were checked.
        chains: How many chains they are in. 0 with `links=False`.
        error: The first problem found, or None.
        broken_at: The `receiptId` where the problem is, or "input N" for an input with no readable id.
        broken_input: Where that record is in what you gave, counting from 1.
        first: The earliest record by `createdAt`, as (receiptId, createdAt).
        last: The newest record by `createdAt`, as (receiptId, createdAt).
        starts: The chains that start at a hash given in `continue_from` rather than at "genesis", as
            (receiptId, that hash).
    """

    ok: bool
    count: int = 0
    chains: int = 0
    error: str | None = None
    broken_at: str | None = None
    broken_input: int | None = None
    first: tuple[str, str] | None = None
    last: tuple[str, str] | None = None
    starts: tuple[tuple[str, str], ...] = ()


class ChainChecks(Protocol):
    """An extra check `verify()` runs on each chain, passed in its `checks` argument.

    An implementation may also define `check_chains(chains)`, which gets every chain at once, for what spans chains.
    It returns the same as `check_chain()`.
    """

    def check_chain(self, chain: list[dict]) -> tuple[str, str | None] | None:
        """Return the first problem in one chain, or None.

        Args:
            chain: One chain's records, in chain order.

        Returns:
            A pair of the problem and the `receiptId` where it is, or None.
        """
        ...


@dataclass
class _Walked:
    """What following the chains counted, as it goes."""

    count: int = 0
    chains: int = 0


class _Broken(LinkHashError):
    """The first problem found, and where. `verify()` turns it into its report; it never escapes."""

    def __init__(self, error: str, where: str | None) -> None:
        super().__init__(error)
        self.error, self.where = error, where


_REQUIRED = ("receiptId", "receiptHash", "prevReceiptHash")
_ID_LENGTH = 128
_ID_RULE = f"isn't 1 to {_ID_LENGTH} printable ASCII characters with no spaces"


def _readable_id(rid: object) -> TypeGuard[str]:
    """Whether a receiptId can name its record in a report: 1 to 128 characters from "!" to "~" (section 1 of
    specs/linkhash-linked-records.md), so printing it can't rewrite a terminal's line."""
    return isinstance(rid, str) and 0 < len(rid) <= _ID_LENGTH and all("!" <= c <= "~" for c in rid)


def public_keys_by_fingerprint(keys: PublicKeys) -> Keys:
    """Return the given public keys by fingerprint, with which identity each key belongs to.

    Args:
        keys: The public keys, as `verify()` takes them.
    """
    return keys_given(keys)


def verify(
    records: Iterable[dict | str | bytes | bytearray],
    public_keys: PublicKeys,
    *,
    types: Sequence[RecordType],
    continue_from: str | Iterable[str] | None = (),
    checks: Sequence[ChainChecks] = (),
    default: RecordType | None = None,
    links: bool = True,
    one_chain_per_key: bool = False,
    chains_ending_under_replaced_keys: bool = False,
) -> Report:
    """Check linked records, in any order, with only public keys.

    Each chain is followed link by link from "genesis". The report names the first problem: a record that can't be
    read, an edited record (its hash), a forged one (its signature), a missing previous record (a gap), two records
    linked to the same one (a fork), or what a record's type finds wrong. It never raises on hostile input.

    By default the records are whole histories, and any number of chains may share one key. To check only each
    chain's records since your last check, pass the hashes you recorded then as `continue_from`.

    Args:
        records: Every record you kept, as dicts or JSON text, in any order.
        public_keys: The public keys records may be sealed with. Give each identity's keys alone, or together in a
            list, oldest first, when its key was replaced. A dict of fingerprint to key also works.
        types: How to read each record, chosen by its `schemaVersion`.
        continue_from: The hashes recorded at your last check, one per chain. Each chain must start at one of them.
            A chain starting at "genesis" is refused unless "genesis" is among them, which is how to allow new chains.
        checks: More checks to run on each chain (see `ChainChecks`).
        default: The type for records whose `schemaVersion` isn't in `types`. By default those are refused.
        links: False checks each record on its own, for a record shown apart from its chain. Links aren't followed,
            so nothing is said about missing records, `continue_from` isn't read, and each check sees a chain of one.
        one_chain_per_key: Refuse a second chain sealed by the same identity's keys. Then a pass means one whole
            history for each key, so a chain left out can't hide behind another.
        chains_ending_under_replaced_keys: Accept a chain whose newest record is sealed by a key that was replaced
            (a later key of its identity is given). By default it is refused: whoever kept the replaced key could
            have started it after the change, and no record can show when. Allow it for chains you know ended, or
            haven't yet moved on, before the change, such as another instance's.

    Returns:
        A `Report`.

    Raises:
        ImportError: A check needs a package that isn't installed, so it couldn't run: nothing is said of the records.
    """
    anchors = {continue_from} if isinstance(continue_from, str) else set(continue_from or ())
    anchors = anchors or {GENESIS}
    by_schema = {t.schema: t for t in types}
    positions: dict = {}  # receiptId -> where it was in the input (1 for the first)
    walked = _Walked()
    starts: list[dict] = []
    try:
        keys = public_keys_by_fingerprint(public_keys)
        by_hash = _read_records(records, keys, by_schema, default, positions)
        if links:
            children, starts = _check_links(by_hash, anchors)
        else:  # each record alone: a chain of one for the checks, whatever it links to
            children = {GENESIS: sorted(by_hash.values(), key=_created)}
        _walk_chains(
            children,
            by_schema,
            default,
            checks,
            walked,
            starts,
            keys,
            follow=links,
            one_per_key=one_chain_per_key,
            replaced_ok=chains_ending_under_replaced_keys,
        )
        if walked.count != len(by_hash):  # only possible with a cycle of hashes, which SHA-256 rules out
            raise _Broken("records that never reach genesis", None)
    except _Broken as b:
        return Report(
            ok=False,
            count=walked.count,
            chains=walked.chains if links else 0,
            error=b.error,
            broken_at=b.where,
            broken_input=positions.get(b.where) if isinstance(b.where, str) else None,
            starts=tuple((r["receiptId"], r["prevReceiptHash"]) for r in starts),
        )
    dated = sorted((_created(r), r["receiptId"]) for r in by_hash.values())
    return Report(
        ok=True,
        count=walked.count,
        chains=walked.chains if links else 0,
        first=(dated[0][1], dated[0][0]) if dated else None,
        last=(dated[-1][1], dated[-1][0]) if dated else None,
        starts=tuple((r["receiptId"], r["prevReceiptHash"]) for r in starts),
    )


def _type_of(r: dict, by_schema: dict, default: RecordType | None) -> RecordType | None:
    schema = r.get("schemaVersion")
    found = by_schema.get(schema) if isinstance(schema, str) else None
    return found or default


def _read_records(
    records: Iterable, keys: dict, by_schema: dict, default: RecordType | None, positions: dict
) -> dict[str, dict]:
    """Check each record on its own and return them by `receiptHash`.

    Fills `positions` with where each `receiptId` was in the input.
    """
    by_hash: dict[str, dict] = {}
    ids: set[str] = set()
    for n, item in enumerate(records, 1):
        try:
            if not isinstance(item, (dict, str, bytes, bytearray)):
                raise ValueError(f"a {type(item).__name__}, not a record (a dict, or its JSON)")
            r = item if isinstance(item, dict) else parse_record(item)
            if not isinstance(r, dict):
                raise ValueError("JSON that isn't an object")
        except (ValueError, TypeError) as e:
            positions[f"input {n}"] = n
            raise _Broken(f"unreadable record ({e})", f"input {n}") from None
        rid = r.get("receiptId")
        where = rid if _readable_id(rid) else f"input {n}"
        positions.setdefault(where, n)
        for key in _REQUIRED:
            if not isinstance(r.get(key), str):
                raise _Broken(f"malformed record: {key} must be a string", where)
        if where != rid:
            raise _Broken(f"malformed record: receiptId {_short(rid)} {_ID_RULE}", where)
        record_type = _type_of(r, by_schema, default)
        if record_type is None:
            known = ", ".join(sorted(by_schema)) or "no type"
            raise _Broken(
                f"unknown schemaVersion {_short(r.get('schemaVersion'))} (this verifier reads {known})", where
            )
        found = _asked(where, record_type.shape, r)
        if found:
            raise _Broken(found, where)
        _check_hash(r, where)
        fingerprint = _asked(where, record_type.key_fingerprint, r)
        if not isinstance(fingerprint, str) or fingerprint not in keys:
            raise _Broken(f"no public key given for {_short(fingerprint)}", where)
        if not verify_signature(keys[fingerprint], r["receiptHash"].encode("utf-8"), r.get("signature")):
            raise _Broken("invalid signature", where)
        if r["receiptHash"] in by_hash:
            raise _Broken("the same record appears twice", where)
        if where in ids:  # where is the receiptId by now
            positions[where] = n  # the second: the first was read
            raise _Broken("two records have this receiptId: a receiptId names one record", where)
        ids.add(where)
        found = _asked(where, record_type.check, r, keys)
        if found:
            raise _Broken(found, where)
        by_hash[r["receiptHash"]] = r
    return by_hash


def _asked[T](where: str | None, check: Callable[..., T], *args: object) -> T:
    """Run one of a record type's checks on hostile input. A check returns a problem rather than raise; if one raises
    anyway, what it raised is the problem of the record at `where` (None: of the chain), since verify() never raises
    on hostile input. A package the check needs and doesn't have is no record's problem: that ImportError is raised."""
    try:
        return check(*args)
    except ImportError:
        raise
    except Exception as e:
        what = "this record" if where is not None else "this chain"
        raise _Broken(f"a check couldn't read {what} ({type(e).__name__}: {_short(e, quoted=False)})", where) from None


def _short(value: object, quoted: bool = True) -> str:
    """A value from hostile input, for an error message: never more than 80 characters of it, and no control
    characters (quoted, they show as Python escapes; unquoted, as \\xNN), so it can't rewrite a terminal's line."""
    text = repr(value) if quoted else "".join(c if c.isprintable() else repr(c)[1:-1] for c in str(value))
    return text if len(text) <= 80 else text[:77] + "..."


def _check_hash(r: dict, where: str) -> None:
    try:
        if record_hash(r) != r.get("receiptHash"):
            raise _Broken("hash mismatch", where)
    except (TypeError, ValueError) as e:
        raise _Broken(f"not canonicalizable ({e})", where) from None
    except RecursionError:
        raise _Broken("not canonicalizable (nested too deeply)", where) from None


def _check_links(by_hash: dict[str, dict], anchors: set) -> tuple[dict, list[dict]]:
    """Check that every link points at a record given or at an allowed start, and that no two records fork.

    Returns the records by the hash they link to, and the first record of each window that starts at a hash in
    `anchors`.
    """
    children: dict[str | None, list[dict]] = {}
    for r in by_hash.values():
        children.setdefault(r.get("prevReceiptHash"), []).append(r)
    if GENESIS not in anchors:  # you said where the file continues from: a new chain isn't that
        for r in children.get(GENESIS, []):
            raise _Broken(
                "it starts a new chain at genesis, not at a hash you gave (to allow new chains, give genesis too)",
                r.get("receiptId"),
            )
    starts: list[dict] = []
    for prev, kids in sorted(children.items(), key=lambda kv: min(_created(k) for k in kv[1])):
        if prev == GENESIS:
            continue
        if len(kids) > 1:
            raise _Broken("two receipts link to the same previous receipt (a fork)", kids[1].get("receiptId"))
        if prev in by_hash:
            continue
        if prev not in anchors:
            partway = "; if the file starts partway through a chain, give continue_from (--continue-from)"
            hint = "" if anchors != {GENESIS} else partway
            raise _Broken(f"its previous receipt is missing (a gap{hint})", kids[0].get("receiptId"))
        starts.append(kids[0])
    return children, starts


def _created(r: dict) -> str:
    created = dict_at(r, "timestamps").get("createdAt")
    return created if isinstance(created, str) else ""


def _sealed_by(record: dict, by_schema: dict, default: RecordType | None) -> object:
    record_type = _type_of(record, by_schema, default)
    return record_type.key_fingerprint(record) if record_type is not None else None


def _one_identity_s(chain: Sequence[dict], keys: Keys, by_schema: dict, default: RecordType | None) -> None:
    """Check that one identity seals the whole chain, and that its keys never go back to one replaced earlier."""
    first = _sealed_by(chain[0], by_schema, default)
    latest = keys.place(first)
    for record in chain[1:]:
        sealed = _sealed_by(record, by_schema, default)
        if not keys.same_identity(first, sealed):
            raise _Broken(
                f"it is sealed by {_short(sealed, quoted=False)}, which isn't a key of the identity this chain is "
                "of: give an identity's keys together, oldest first",
                record.get("receiptId"),
            )
        place = keys.place(sealed)
        if place < latest:
            raise _Broken(
                f"it is sealed by {_short(sealed, quoted=False)}, a key replaced earlier in this chain: a key that "
                "was replaced signs nothing after",
                record.get("receiptId"),
            )
        latest = place


def _not_under_a_replaced_key(chain: Sequence[dict], keys: Keys, by_schema: dict, default: RecordType | None) -> None:
    """Check that the chain's newest record isn't sealed by a replaced key. A chain sealed only by keys replaced since
    could have been started by whoever kept one of them, after the change: nothing in the records can show when."""
    newest = _sealed_by(chain[-1], by_schema, default)
    if keys.replaced(newest):
        raise _Broken(
            f"its chain ends under {_short(newest)}, a key replaced by a later one: whoever kept the replaced key "
            "could have written it after the change. If it ended before the change (another instance's chain, "
            "say), allow it: chains_ending_under_replaced_keys",
            chain[-1].get("receiptId"),
        )


def _walk_chains(
    children: dict,
    by_schema: dict,
    default: RecordType | None,
    checks: Sequence[ChainChecks],
    walked: _Walked,
    starts: Sequence,
    keys: Keys,
    follow: bool = True,
    one_per_key: bool = False,
    replaced_ok: bool = False,
) -> None:
    """Follow each chain from its start and run the checks.

    On each chain, each type's checks run on its own records, then the caller's checks on the whole chain. The
    checks that span chains run last.
    """
    chains: list[list[dict]] = []
    sealed_by: set = set()
    for root in [*children.get(GENESIS, []), *starts]:
        walked.chains += 1
        if one_per_key and follow:
            whose = keys.identity(_sealed_by(root, by_schema, default))
            if whose in sealed_by:
                raise _Broken(
                    f"a second chain sealed by {_short(_sealed_by(root, by_schema, default), quoted=False)} or "
                    "another of its identity's keys: one chain for each identity was asked for",
                    root.get("receiptId"),
                )
            sealed_by.add(whose)
        chain: list[dict] = []
        node: dict | None = root
        while node is not None:
            chain.append(node)
            walked.count += 1
            following = children.get(node["receiptHash"]) if follow else None
            node = following[0] if following else None
        chains.append(chain)
        if follow:
            _one_identity_s(chain, keys, by_schema, default)
            if not replaced_ok:
                _not_under_a_replaced_key(chain, keys, by_schema, default)
        by_type: dict[int, tuple[RecordType, list[dict]]] = {}
        for r in chain:
            record_type = _type_of(r, by_schema, default)
            if record_type is not None:
                by_type.setdefault(id(record_type), (record_type, []))[1].append(r)
        for record_type, own in by_type.values():
            found = _asked(None, record_type.check_chain, own)  # which record, it can't say
            if found:
                raise _Broken(*found)
        for check in checks:
            found = _asked(None, check.check_chain, chain)
            if found:
                raise _Broken(*found)
    for check in checks:
        across: Callable[[list[list[dict]]], tuple[str, str | None] | None] = getattr(
            check, "check_chains", lambda _: None
        )
        found = _asked(None, across, chains)
        if found:
            raise _Broken(*found)
