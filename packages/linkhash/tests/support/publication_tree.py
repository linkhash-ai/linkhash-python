"""A publication's tree for tests: what a publishing service makes (Linked records §4.3), made here only so the
tests have publications to check. The library checks publications; it doesn't make them."""

import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from linkhash.core.merkle import inclusion_proof, tree_hash
from linkhash.core.publications import PROOF_SCHEMA, entry


@dataclass(frozen=True)
class Publication:
    top: str
    proofs: Mapping[tuple[str, str], dict] = field(default_factory=dict)


def publish(tenants: Mapping[str, Mapping[str, dict]], blind=secrets.token_bytes) -> Publication:
    """The publication of these chains' newest anchors: {tenant: {chain: its newest anchor}}."""
    names = sorted(t for t in tenants if tenants[t])
    if not names:
        raise ValueError("a publication covers at least one chain's anchor")
    blinds = {(t, c): blind(32) for t in names for c in sorted(tenants[t])}
    entries = {t: [entry(tenants[t][c]["anchorHash"], blinds[t, c]) for c in sorted(tenants[t])] for t in names}
    roots = [tree_hash(entries[t]) for t in names]
    top = "sha256:" + tree_hash(roots).hex()
    proofs = {}
    for at, tenant in enumerate(names):
        for index, chain in enumerate(sorted(tenants[tenant])):
            anchor = tenants[tenant][chain]
            proofs[tenant, chain] = {
                "schemaVersion": PROOF_SCHEMA,
                "anchorId": anchor["anchorId"],
                "anchorHash": anchor["anchorHash"],
                "blind": blinds[tenant, chain].hex(),
                "inTenant": _place(index, entries[tenant]),
                "inAll": _place(at, roots),
                "top": top,
            }
    return Publication(top, proofs)


def _place(index: int, entries: Sequence[bytes]) -> dict:
    return {"index": index, "size": len(entries), "path": [h.hex() for h in inclusion_proof(index, entries)]}
