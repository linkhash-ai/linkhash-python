"""`provo verify`'s first step: the receipts' hashes, signatures and links, each rail's rules, anchors and
publications, decisions and countersignatures.
"""

from collections.abc import Iterable, Sequence
from pathlib import Path

from ..spec.verify import verify
from ._files import read_lines
from ._keys import agents_keys, policy_service_key, vault_key
from ._printable import say
from ._report import print_report


def verify_command(
    path: str | Path,
    pubkeys: Iterable[str] | None,
    lines: list[bytes],
    line_of: list[int],
    continue_from: Sequence[str] = (),
    policy_service_keys: Sequence[str] = (),
    vault_keys: Sequence[str] = (),
    each: bool = False,
    anchors: str | Path | None = None,
    one_chain_per_key: bool = False,
    publications: str | Path | None = None,
    unsigned_policies: Sequence[str] = (),
    replaced_keys_ending_chains: bool = False,
) -> int:
    """Check the receipts with `verify()`, with every rail's own checks, and print the report; return the exit code.

    A file with no receipts fails: "no receipts: nothing was checked"."""
    keys = agents_keys(pubkeys)
    say(f"receipts file: {path}")
    services = [policy_service_key(k) for k in policy_service_keys]
    vaults = [vault_key(k) for k in vault_keys]
    if anchors is not None and each:
        raise ValueError("--anchors cover chains: they aren't checked with --each")
    kept = read_lines(anchors)[0] if anchors is not None else None
    published = read_lines(publications)[0] if publications is not None else None
    report = verify(
        lines,
        keys,
        continue_from=continue_from,
        policy_service_keys=services,
        vaults=vaults,
        links=not each,
        anchors=kept,
        one_chain_per_key=one_chain_per_key,
        publications=published,
        unsigned_policies=unsigned_policies,
        chains_ending_under_replaced_keys=replaced_keys_ending_chains,
    )
    return print_report(report, line_of, vaults_given=bool(vault_keys), each=each, anchored=kept, published=published)
