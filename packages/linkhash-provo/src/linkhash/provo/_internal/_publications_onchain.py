"""Check publications against the medium they were written to (linked records spec, section 4.3).

`verify(publications=...)` checks publication records against a chain's anchors, offline. `check_written()` asks the
medium what only it can say. A medium is named as in CAIP-2 (`"eip155:84532"`), and its namespace picks the reader
from READERS. Only EVM chains (`eip155`) are read so far.
"""

from __future__ import annotations

import http.client
from collections.abc import Iterable

from linkhash.core.parse import parse_record
from linkhash.core.publication_records import record_problem

from . import _publications_evm
from ._jsonrpc import RpcError
from ._publications_medium import NotAsWritten, Reader, Reading, Written

READERS: dict[str, Reader] = {_publications_evm.NAMESPACE: _publications_evm.read}


def _records(publications: Iterable) -> list[dict]:
    """Return the records in the order written, checking each is well formed, none missing, all on one medium."""
    given = []
    for n, item in enumerate(publications, 1):
        try:
            record = parse_record(item) if isinstance(item, str | bytes | bytearray) else item
        except ValueError as e:
            raise NotAsWritten(f"unreadable publication record ({e}), given at place {n}") from None
        found = record_problem(record)
        if found:
            raise NotAsWritten(f"{found} (the record given at place {n})")
        given.append(record)
    if not given:
        raise NotAsWritten("no publication records were given, so nothing says which medium to read")
    given.sort(key=lambda r: r["position"])
    for before, record in zip(given, given[1:], strict=False):
        if record["position"] != before["position"] + 1:
            raise NotAsWritten(f"publication {before['position'] + 1} is missing", record["position"])
    for record in given:
        medium = record.get("medium")
        if not isinstance(medium, str) or not all(medium.partition(":")[::2]):
            raise NotAsWritten(
                "its medium isn't a network's name (namespace:reference, as eip155:84532)", record["position"]
            )
        if medium != given[0]["medium"]:
            raise NotAsWritten(
                f"it names another medium ({medium[:80]!r}) than the first ({given[0]['medium'][:80]!r}): one run of "
                "publications is written to one medium",
                record["position"],
            )
    return given


def check_written(publications: Iterable, publisher: str, rpc_url: str) -> Written:
    """Check that publications were written to their medium as their records say, and that none after them is withheld.

    On an EVM chain, each record's transaction must be in a block on the node's chain, sent from `publisher` with
    the record's nonce, and carry exactly the record's top hash and the one before it. The address must also have
    sent exactly as many transactions as the newest record's position; more means publications are withheld. Records
    starting at position 1 are the whole run; later ones are everything since an earlier check. A medium of any
    other namespace can't be read here and is reported as a failure.

    This doesn't check the proofs or the links between records; run `verify(publications=...)` for those.

    Args:
        publications: One run's publication records, as dicts or JSON, in any order, all naming one medium and one
            writer.
        publisher: The address that writes them. Get it from somewhere the writer can't quietly change, not from
            the records, since a record's `from` is only what the writer says.
        rpc_url: A node of that medium, which is trusted.

    Returns:
        The result. Every problem is reported in it, an unreachable node included; it never raises.
    """
    found = Reading()
    try:
        given = _records(publications)
        medium = given[0]["medium"]
        reader = READERS.get(medium.partition(":")[0])
        if reader is None:
            raise NotAsWritten(
                f"publications on {medium[:80]!r} can't be read here: this verifier reads "
                f"{', '.join(sorted(READERS))} networks"
            )
        reader(given, medium, publisher, rpc_url, found)
    except NotAsWritten as e:
        where = f"publication {e.position}" if e.position is not None else None
        return Written(ok=False, error=e.error, broken_at=where, count=found.count, newest_at=found.newest_at)
    except RpcError as e:
        error = f"the node answered with an error: {str(e)[:200]}"
        return Written(ok=False, unread=True, error=error, count=found.count, newest_at=found.newest_at)
    except (OSError, ValueError, http.client.HTTPException) as e:
        error = f"the node can't be read ({str(rpc_url)[:200]}): {str(e)[:200]}"
        return Written(ok=False, unread=True, error=error, count=found.count, newest_at=found.newest_at)
    except TypeError:
        error = "the publications aren't a list of publication records"
        return Written(ok=False, error=error, count=found.count, newest_at=found.newest_at)
    return Written(ok=True, count=found.count, newest_at=found.newest_at)
