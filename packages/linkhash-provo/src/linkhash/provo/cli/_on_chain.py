"""`provo verify --check-on-chain`: each settled payment asked about on its network."""

import argparse
import os
from collections.abc import Iterable

from ._exit_codes import BROKEN, UNCHECKED
from ._files import readable_receipts
from ._printable import say


def networks(given: Iterable[str]) -> dict:
    """{network: RPC URL} from --check-on-chain's NETWORK=RPC_URL entries. Raises ValueError for one that isn't."""
    rpc = {}
    for spec in given:
        network, _, url = spec.partition("=")
        if not network or not url.startswith(("https://", "http://")):
            raise ValueError(f"--check-on-chain takes NETWORK=RPC_URL (an http(s) URL), not {spec!r}")
        rpc[network] = url
    return rpc


def on_chain_command(args: argparse.Namespace, lines: list[bytes], line_of: list[int]) -> int:
    """Ask each network's node about the settled receipts' transactions (check_on_chain), print what it said and
    return the exit code: BROKEN when the chain doesn't back one, UNCHECKED when a node didn't answer."""
    if not args.check_on_chain:
        return 0
    from .._internal._onchain import check_on_chain

    rpc = networks(args.check_on_chain)
    receipts, numbered = readable_receipts(lines, line_of)
    numbers = {r.get("receiptId"): n for r, n in zip(receipts, numbered, strict=True)}
    report = check_on_chain(receipts, rpc=rpc, toncenter_api_key=os.environ.get("TONCENTER_API_KEY") or None)
    say(
        f"on-chain: {len(report.confirmed)} confirmed, {len(report.mismatched)} not backed by the chain, "
        f"{len(report.unchecked)} not checked"
    )
    reasons: dict[str, int] = {}
    for _, why in report.unchecked:
        reasons[why] = reasons.get(why, 0) + 1
    for why, n in reasons.items():
        say(f"  not checked ({n}): {why}")
    for rid, why in report.mismatched:
        say(f"  NOT BACKED at line {numbers.get(rid, '?')} ({rid}): {why}")
    for wallet, why in report.unscanned:
        say(f"  wallet not listed: {wallet}: {why}")
    if report.unrecognized:
        say(
            f"  unrecognized: {len(report.unrecognized)} outgoing transfer(s) from the paying wallets, in the span "
            "these receipts cover, that no receipt names (a payment made outside Provo, one interrupted before "
            "its receipt, or the owner moving funds: check them yourself):"
        )
        for u in report.unrecognized:
            say(
                f"    {u['network']} · from {u['payer']} · {u['amount']} (atomic) of {u['token']} "
                f"to {u['to']} · tx {u['tx']}"
            )
    if report.mismatched:
        return BROKEN
    return UNCHECKED if report.unanswered else 0
