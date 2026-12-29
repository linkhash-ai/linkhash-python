"""The publication reader for EVM chains (`eip155` media), over plain JSON-RPC.

It asks the node it is given, which it trusts, that each record's transaction is in a block, sent by the publisher
with the record's nonce, and carries the record's top hash and the one before it. An EVM address numbers its
transactions, and the publisher's address writes nothing else, so a higher transaction count means a withheld
publication.
"""

from __future__ import annotations

from datetime import UTC, datetime

from linkhash.core.publications import payload

from ._jsonrpc import json_rpc
from ._publications_medium import NotAsWritten, Reading

NAMESPACE = "eip155"


def _hex_of(value: object, digits: int) -> str | None:
    """Return `value` lowercased if it is 0x and that many hex digits, else None."""
    if not isinstance(value, str) or len(value) != digits + 2 or not value.startswith(("0x", "0X")):
        return None
    try:
        bytes.fromhex(value[2:])
    except ValueError:
        return None
    return value.lower()


def _number(value: object) -> int | None:
    """Return a node's quantity (0x...) as a number, or None."""
    try:
        return int(value, 16) if isinstance(value, str) and value.startswith("0x") else None
    except ValueError:
        return None


def _as_recorded(given: list[dict], medium: str, publisher: str | None) -> int:
    """Return the chain id the medium names, after checking each record names a transaction hash and this publisher."""
    if publisher is None:
        raise NotAsWritten("the publisher's address isn't an EVM address (0x and 40 hex digits)")
    reference = medium.partition(":")[2]
    if not reference.isascii() or not reference.isdigit() or len(reference) > 32:  # CAIP-2's longest
        raise NotAsWritten(f"{medium[:80]!r} isn't an EVM chain (eip155:<chain id>)")
    for record in given:
        if _hex_of(record.get("transaction"), 64) is None:
            raise NotAsWritten("its transaction isn't a transaction hash (0x and 64 hex digits)", record["position"])
        if _hex_of(record.get("from"), 40) != publisher:
            raise NotAsWritten(
                f"it says it was written from {str(record.get('from'))[:80]!r}, not from the publisher's address",
                record["position"],
            )
    return int(reference)


def _as_sent(record: dict, medium: str, publisher: str, rpc_url: str) -> dict:
    """Return the record's transaction from the node, checking it is in a block, from the publisher, carries the
    record's top hash and the one before it, and has the record's nonce."""
    position = record["position"]
    sent = json_rpc(rpc_url, "eth_getTransactionByHash", [record["transaction"]])
    if not isinstance(sent, dict):
        raise NotAsWritten(f"its transaction isn't on {medium} ({record['transaction']})", position)
    if _number(sent.get("blockNumber")) is None:
        raise NotAsWritten("its transaction isn't in a block yet", position)
    if _hex_of(sent.get("from"), 40) != publisher:
        raise NotAsWritten(
            f"its transaction was sent from {str(sent.get('from'))[:80]!r}, not from the publisher's address", position
        )
    if str(sent.get("input")).lower() != "0x" + payload(record["top"], record["prevTop"]).hex():
        raise NotAsWritten("its transaction doesn't carry its top hash and the one before it", position)
    if _number(sent.get("nonce")) != record["nonce"]:
        raise NotAsWritten(
            f"its transaction is number {_number(sent.get('nonce'))} from the address, the record says "
            f"{record['nonce']}",
            position,
        )
    return sent


def read(given: list[dict], medium: str, publisher: str, rpc_url: str, found: Reading) -> None:
    """Read publications from an EVM chain; a medium reader for `check_written()`."""
    writer = _hex_of(publisher, 40)
    chain_id = _as_recorded(given, medium, writer)
    assert writer is not None  # _as_recorded refused it otherwise
    chain = _number(json_rpc(rpc_url, "eth_chainId", []))
    if chain != chain_id:
        raise NotAsWritten(
            f"the node is of chain {chain if chain is not None else 'unknown'}, the publications say {medium}"
        )
    newest: dict = {}
    for record in given:
        newest = _as_sent(record, medium, writer, rpc_url)
        found.count += 1
    written = _number(json_rpc(rpc_url, "eth_getTransactionCount", [writer, "latest"]))
    if written is None:
        raise NotAsWritten("the node didn't say how many transactions the address has sent")
    first, shown = given[0]["position"], given[-1]["position"]
    if written != shown:
        raise NotAsWritten(
            f"the address has written {written:,} publications, {len(given):,} "
            f"{'was' if len(given) == 1 else 'were'} given"
            + (f" (numbers {first:,} to {shown:,})" if first != 1 else "")
        )
    block = json_rpc(rpc_url, "eth_getBlockByNumber", [newest["blockNumber"], False])
    at = _number(block.get("timestamp")) if isinstance(block, dict) else None
    if at is None:
        raise NotAsWritten("the node didn't give the block of its transaction", shown)
    found.newest_at = datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
