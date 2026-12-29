"""Publication records for tests, as a publishing service would give them, and the medium they were written to.

records() publishes rounds of anchors with the tests' own tree (support.publication_tree) and gives each
chain its records. written()
is what an EVM node answers about them (for support.evm_node.EvmNode(answers=…)): one transaction for each
publication, sent from the publisher's address in order, in blocks 12 seconds apart."""

import hashlib
from datetime import UTC, datetime

from linkhash.core.publication_records import SCHEMA
from linkhash.core.publications import FIRST, payload

from support.publication_tree import publish

PUBLISHER = "0x52a1" + "c0de" * 9
MEDIUM = "eip155:84532"
FIRST_BLOCK, FIRST_BLOCK_AT = 5_000, datetime(2026, 11, 27, 10, 0, 0, tzinfo=UTC)


def records(rounds: list[dict], start: int = 1, prev: str = FIRST) -> dict[tuple[str, str], list[dict]]:
    """Each chain's publication records for these publications, one after the other. rounds: for each publication,
    {tenant: {chain: its newest anchor}}; a chain named in any round gets a record for every round, with no proof
    for a round it isn't in. start, prev: the first one's position, and the top hash before it."""
    chains = {(tenant, chain) for tenants in rounds for tenant in tenants for chain in tenants[tenant]}
    out: dict[tuple[str, str], list[dict]] = {key: [] for key in chains}
    for position, tenants in enumerate(rounds, start):
        made = publish(tenants)
        at = datetime.fromtimestamp(FIRST_BLOCK_AT.timestamp() + 12 * (position - 1), UTC)
        for key in chains:
            out[key].append(
                {
                    "schemaVersion": SCHEMA,
                    "position": position,
                    "top": made.top,
                    "prevTop": prev,
                    "medium": MEDIUM,
                    "from": PUBLISHER,
                    "transaction": "0x" + hashlib.sha256(payload(made.top, prev)).hexdigest(),
                    "nonce": position - 1,
                    "publishedAt": at.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                    "proof": made.proofs.get(key),
                }
            )
        prev = made.top
    return out


def written(publications: list[dict], sent: int | None = None, chain_id: int = 84532) -> dict:
    """What the medium's node answers about these publications. sent: how many transactions the publisher's address
    has sent (by default, up to the newest publication given). Any other address has sent none, and so had the
    publisher's at an earlier block than the latest."""
    by_hash = {
        p["transaction"]: {
            "hash": p["transaction"],
            "from": PUBLISHER,
            "to": PUBLISHER,
            "nonce": hex(p["nonce"]),
            "input": "0x" + payload(p["top"], p["prevTop"]).hex(),
            "blockNumber": hex(FIRST_BLOCK + p["nonce"]),
        }
        for p in publications
    }

    count = max((p["position"] for p in publications), default=0) if sent is None else sent

    def sent_by(_method, params):
        return hex(count if [params[0].lower(), params[1]] == [PUBLISHER, "latest"] else 0)

    def block(_method, params):
        n = int(params[0], 16)
        return {"number": hex(n), "timestamp": hex(int(FIRST_BLOCK_AT.timestamp()) + 12 * (n - FIRST_BLOCK))}

    return {
        "eth_chainId": hex(chain_id),
        "eth_getTransactionByHash": lambda _method, params: by_hash.get(params[0]),
        "eth_getTransactionCount": sent_by,
        "eth_getBlockByNumber": block,
    }
