"""`provo verify --mandate-issuer-keys`: the receipts checked against the AP2 mandates they were made under."""

import argparse
import json
from pathlib import Path
from typing import Any

from ._files import read_text, readable_receipts
from ._keys import issuer_keys
from ._printable import say


def mandates_command(args: argparse.Namespace, lines: list[bytes], line_of: list[int]) -> int:
    """Check the receipts against the AP2 mandates they carry (check_chain), and print what it found."""
    receipts, numbered = readable_receipts(lines, line_of)
    refs = [str((r.get("intent") or {}).get("mandateRef") or "") for r in receipts]
    claimed = {ref.split(":")[1] for ref in refs if ref.startswith("ap2:") and ref.count(":") >= 2}
    under = sum(1 for ref in refs if ref.startswith("ap2:"))
    beside = _beside_mandates(args.mandates) if args.mandates else None
    if not args.mandate_issuer_keys:
        if claimed:
            say(
                f"mandates: {under} receipts were made under {len(claimed)} AP2 mandate(s): not checked "
                "(add --mandate-issuer-keys)"
            )
        return 0
    try:
        from ..mandates.ap2 import check_chain
    except ImportError as e:
        raise ValueError(f"checking mandates needs the AP2 SDK (see the developer guide, docs/mandates.md): {e}") from e
    keys = issuer_keys(args.mandate_issuer_keys)
    if not claimed:
        say("mandates: no receipt was made under an AP2 mandate")
        return 0
    numbers = {r.get("receiptId"): n for r, n in zip(receipts, numbered, strict=True)}
    reports = check_chain(receipts, issuer_keys=keys, mandates=beside)
    return 0 if all([_print_mandate(report, numbers) for report in reports]) else 1


def _print_mandate(report: Any, numbers: dict) -> bool:
    """One mandate's report, printed; False when a receipt went beyond it."""
    line = f"mandate {report.mandate[:12]}…: {report.count} receipts"
    if report.issuer:
        line += f", issued by {report.issuer}"
    if report.spent:
        line += f", spent {report.spent['amount']} {report.spent['currency']}"
    if report.left:
        line += f", {report.left['amount']} {report.left['currency']} left"
    say(line + (f", {report.uses} uses" if report.issuer else ""))
    if report.unchecked:  # kept beside them and not given: not a finding
        say(
            f"  {len(report.unchecked)} receipts were made under it with the mandate beside them: not checked "
            "(add --mandates)"
        )
        if len(report.unchecked) == report.count and report.ok:
            return True
    if report.checked:
        say("  checked: " + ", ".join(report.checked))
    for rid, why in report.flags:  # not a finding: what the receipts alone can't settle
        say(f"  FLAGGED at line {numbers.get(rid, '?')} ({rid}): {why}")
    if report.ok:
        say("  within it" if not report.flags else "  within it, unless the flags above are overspending")
        return True
    for rid, why in report.violations:
        say(f"  BEYOND IT at line {numbers.get(rid, '?')} ({rid}): {why}")
    return False


def _beside_mandates(path: str | Path) -> dict[str, str]:
    """--mandates: {receiptId: presentation}, from one JSON object per line."""
    found: dict[str, str] = {}
    for n, line in enumerate(read_text(path, "the mandates").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            row = None
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("receiptId"), str)
            or not isinstance(row.get("mandate"), str)
        ):
            raise ValueError(f'{path}, line {n}: not {{"receiptId": …, "mandate": the AP2 presentation}}')
        found[row["receiptId"]] = row["mandate"]
    return found
