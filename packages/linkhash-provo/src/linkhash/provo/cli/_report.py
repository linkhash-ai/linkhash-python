"""Printing what `provo verify` found."""

from collections.abc import Sequence

from ..spec.verify import Report
from ._printable import say


def print_report(
    report: Report,
    line_of: Sequence[int] | None = None,
    vaults_given: bool = False,
    each: bool = False,
    anchored: object = None,
    published: object = None,
) -> int:
    """Print a verification report and return the exit code: 0 when it holds, 1 when it doesn't.

    The report's form is section 7 of specs/provo-receipt-format.md.

    Args:
        report: What `provo.verify()` returned.
        line_of: The file's line number for each receipt given, in order, to name where a problem is.
        vaults_given: The vaults' keys were given, so countersignatures were checked.
        each: Each receipt was checked on its own, without following links.
        anchored: Anything but None when anchors were given.
        published: Anything but None when publication records were given.
    """
    if report.ok:
        if each:
            say(f"receipts: {report.count:,}, each on its own        links: not followed        signatures: all valid")
        else:
            say(
                f"receipts: {report.count:,} in {report.chains} chain{'s' if report.chains != 1 else ''}        "
                "links: intact        signatures: all valid"
            )
        if report.first and report.last:
            (first, at), (last, until) = report.first, report.last
            say(f"first:   {first} ({at[:10] or '?'})    last: {last} ({until[:10] or '?'})")
        if report.count:
            say("statuses: " + " · ".join(f"{k} {v:,}" for k, v in sorted(report.statuses.items())))
        if anchored is not None:  # what the anchors cover, and what they say nothing about
            say(
                f"anchors: {report.anchors:,} hold, covering {report.anchored:,} receipts; "
                f"{report.unanchored:,} after the newest anchor aren't covered"
            )
        if published is not None:  # what the published anchors cover; the medium is read after this
            say(
                f"published: {report.publications:,} publication{'s' if report.publications != 1 else ''} "
                f"hold{'s' if report.publications == 1 else ''}, covering {report.published:,} receipts; "
                f"{report.unpublished:,} receipts not yet published"
            )
        if vaults_given and anchored is not None:  # a vault's countersignature of an anchor is outside its hash too
            say(
                f"witnessed: a vault countersigned anchors covering {report.witnessed:,} "
                f"of {report.anchored:,} anchored receipts"
            )
        if vaults_given:  # a settled countersignature is outside the hash: what's missing shows only here
            settled = report.statuses.get("settled", 0)
            say(f"vault:   {report.countersigned:,} of {settled:,} settled receipts carry its settled countersignature")
        for left in report.uncounted:  # a retired or leaked vault key's, with nothing but the agent to date it
            say(f"uncounted: {left['type']} countersignature of {left['of']}: {left['reason']}")
        for policy_id, n in sorted(report.unsigned.items()):  # a policy service's word that only the agent signed
            say(
                f"unsigned: {n:,} {'receipts carry' if n != 1 else 'receipt carries'} a decision of policy {policy_id} "
                "with no token: the agent's word alone that its service decided"
            )
        for rid, prev in report.starts:  # a window: where each chain starts in this file
            say(f"starts: {rid} continues from {prev} (the hash you gave)")
        if each:
            say("note:    nothing is said of receipts that aren't in this file: run without --each on whole histories")
        if report.chains > 1 and not report.starts:  # many instances, or a prev_hash that wasn't passed on
            say(
                f"note:    {report.chains} chains, each from genesis: one per instance of your agent is fine; one "
                "writer should have one (pass each receipt's receiptHash as the next prev_hash)"
            )
        say("result:  OK")
        return 0
    where = report.broken_at or ""
    n = report.broken_input
    if n is not None and line_of is not None and 0 < n <= len(line_of):  # the file's own line number, from 1
        line = f"line {line_of[n - 1]}"
        where = line if where in ("", f"input {n}") else f"{where} ({line})"
    say(f"result:  BROKEN at {where}: {report.error}" if where else f"result:  BROKEN: {report.error}")
    return 1
