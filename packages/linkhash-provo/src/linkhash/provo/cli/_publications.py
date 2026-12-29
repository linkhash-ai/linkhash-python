"""`provo verify --publications`: which options go together, and reading the publications from their medium."""

import argparse

from linkhash.core.parse import parse_record

from ._exit_codes import BROKEN, UNCHECKED
from ._files import read_lines
from ._on_chain import networks
from ._printable import say


def publication_options(args: argparse.Namespace) -> None:
    """Refuse options about publications that can't go together, before anything is checked."""
    if args.publications is not None and args.each:
        raise ValueError("--publications cover chains: they aren't checked with --each")
    if args.publications is not None and args.anchors is None:
        raise ValueError("--publications are checked against the chain's anchors: give --anchors too")
    if args.publisher is not None and args.publications is None:
        raise ValueError("--publisher says who wrote the publications: give --publications too")
    if args.publications_node is not None and args.publisher is None:
        raise ValueError("--publications-node is where --publisher's publications are read: give --publisher too")
    if args.publisher is not None and not args.check_on_chain and args.publications_node is None:
        raise ValueError(
            "--publisher reads the publications from their medium: give that chain's node too "
            "(--publications-node RPC_URL)"
        )


def written_command(args: argparse.Namespace) -> int:
    """Read the publications from their medium (check_written) when the publisher's address and that chain's node
    were given, and print what it found; or say plainly that the medium wasn't read."""
    if args.publications is None:
        return 0
    if args.publisher is None:
        say(
            "on chain:  not read: the publications were checked against the anchors only, not that they were "
            "written anywhere (add --publisher and --publications-node)"
        )
        return 0
    from .._internal._publications_onchain import check_written

    records = [parse_record(line) for line in read_lines(args.publications)[0]]  # verify() read them just now
    medium = str(records[0].get("medium")) if records else None
    node = args.publications_node or networks(args.check_on_chain).get(medium)
    if records and not node:
        say(f"on chain:  not read: no node was given for the publications' medium ({medium}): --publications-node")
        return UNCHECKED
    found = check_written(records, args.publisher, node or "")
    if found.unread:
        say(f"on chain:  not read: {found.error} ({found.count:,} of {len(records):,} found)")
        return UNCHECKED
    if not found.ok:
        where = f" at {found.broken_at}" if found.broken_at else ""
        say(f"on chain:  BROKEN{where}: {found.error} ({found.count:,} of {len(records):,} found)")
        return BROKEN
    newest = f"; newest at {found.newest_at}" if found.newest_at else ""
    say(f"on chain:  {found.count:,} of {len(records):,} found at {medium} from {args.publisher}{newest}")
    return 0
