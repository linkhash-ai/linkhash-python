"""provo-sdk-check: whether the payment SDKs installed here are ones Provo still reads as it was tested to.

    provo-sdk-check                          # every SDK Provo reads
    provo-sdk-check x402 stripe              # just these
    provo-sdk-check --live provo.test.json   # also what your card issuers' test accounts sent, read-only
    provo-sdk-check --ucp https://shop.example   # also the UCP version a business speaks
    provo-sdk-check --strict                 # also fail on new values to review (for CI)
    provo-sdk-check --json                   # the reports as JSON

Live checks only read, and only with test credentials. --live takes a config in provo.json's format, of which only
the card issuers are read. It refuses a Stripe key that isn't a test-mode key, or Lithic set to anything but its
sandbox, before it makes any client.

Exits 0 when every installed SDK reads as tested; 1 when something Provo reads has changed, a live check couldn't
read, or, with --strict, there are new values to review; 2 on a usage error."""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from importlib.metadata import version as installed_version
from typing import TYPE_CHECKING

from . import SDKS, SPECS, check, live
from ._read import version

if TYPE_CHECKING:
    from ._report import LiveReport, SdkReport

__all__ = [
    "main",
]


def _lines(r: SdkReport) -> list[str]:
    if r.installed is None:
        return [f"{r.sdk}: not installed (Provo is tested with {r.tested})"]
    head = f"{r.sdk} {r.installed}" + ("" if r.installed == r.tested else f" (Provo is tested with {r.tested})")
    if not r.broken and not r.new:
        return [f"{head}: ok, {r.checked} checks"]
    out = [f"{head}: {len(r.broken)} change(s) Provo can't read" if r.broken else f"{head}: ok, {r.checked} checks"]
    for f in r.broken:
        out += [f"  - {f.what}, in {f.where}", f"    then: {f.then}"]
    if r.new:
        out.append(f"  {len(r.new)} new value(s) Provo reads as its default, to review:")
        for f in r.new:
            out += [f"  - {f.what}, in {f.where}", f"    then: {f.then}"]
    return out


def _live_lines(r: LiveReport) -> list[str]:
    if r.source == "config":
        return [f"{r.account}: {r.error}"]
    name = f"ucp {r.account}" if r.source == "ucp" else f"{r.source}, {r.account}"
    if r.error:
        return [f"{name}: couldn't read it: {r.error}"]
    read = ", ".join(f"{n} {kind}" for kind, n in r.read)
    said = f"{r.says}: " if r.says else ""
    if not r.new:
        return [f"{name}: read {read}: {said}every label one Provo knows"]
    out = [f"{name}: read {read}: {said}{len(r.new)} label(s) Provo doesn't know, read as its default:"]
    for f in r.new:
        out += [f"  - {f.what}, in {f.where}", f"    then: {f.then}"]
    return out


def main(argv: list[str] | None = None) -> int:
    """Run the command line and return its exit code.

    Args:
        argv: The arguments, without the program's name; the process's own by default.
    """
    parser = argparse.ArgumentParser(prog="provo-sdk-check", description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("sdks", nargs="*", metavar="SDK", help=f"only these: {', '.join(SDKS)}")
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {installed_version('linkhash-provo-sdk-check')}"
    )
    parser.add_argument(
        "--live",
        metavar="CONFIG",
        help="also read your card issuers' test accounts: a provo.json of test credentials (only its card issuers)",
    )
    parser.add_argument("--ucp", metavar="URL", action="append", default=[], help="also read a UCP business's profile")
    parser.add_argument("--limit", type=int, default=100, help="how many of each, newest first, a live check reads")
    parser.add_argument("--strict", action="store_true", help="also fail on new values to review")
    parser.add_argument("--json", action="store_true", help="print the reports as JSON")
    args = parser.parse_args(argv)
    if args.limit < 1:
        parser.error("--limit: at least 1")
    try:
        reports = check(*args.sdks)
    except ValueError as e:
        parser.error(str(e))
    lives = live(args.live, ucp=args.ucp, limit=args.limit) if args.live or args.ucp else []
    failed = (
        any(r.broken for r in reports)
        or any(r.error for r in lives)
        or (args.strict and any(r.new for r in [*reports, *lives]))
    )
    if args.json:
        out = {
            "sdks": [{**dataclasses.asdict(r), "ok": r.ok} for r in reports],
            "live": [{**dataclasses.asdict(r), "ok": r.ok} for r in lives],
        }
        print(json.dumps(out, indent=2))
        return 1 if failed else 0
    print(f"Provo {version('linkhash-provo') or '(not installed)'}: the SDKs it reads, as installed here\n")
    for r in reports:
        print("\n".join(_lines(r)))
        for why in r.skipped:
            print(f"  not checked here: {why}")
    if lives:
        print("\nLive, read-only, with test credentials:\n")
        for r in lives:
            print("\n".join(_live_lines(r)))
        print("x402, MPP and ACP have no read-only way to see what their servers send: only payments show it.")
    specs = " and ".join(f"{name} {v}" for name, v in SPECS.items())
    print(f"\nACP has no SDK: Provo reads its checkouts as {specs} defines them.")
    if any(r.broken for r in reports):
        print(
            "\nSomething Provo reads has changed: keep the version Provo is tested with until a Provo release reads it."
        )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
