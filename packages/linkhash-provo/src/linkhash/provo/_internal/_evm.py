"""Read EVM chains through web3.py, for the lookups (`resolve()`, `resolve_channel()`, `resolve_session()`,
`check_on_chain()`).

Every read fails the same way for every caller, which decides what it means: RpcError for an error reply, None when
the node has no answer yet, OSError when it can't be reached, and ValueError for a URL that isn't http(s).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import TYPE_CHECKING

from ._jsonrpc import RpcError

if TYPE_CHECKING:
    from eth_typing import ChecksumAddress
    from web3 import Web3

# Public nodes refuse some clients' default agents (HTTP 403), so Provo names itself. These replace web3's own headers,
# so they declare the JSON body too; some nodes refuse a request that doesn't (HTTP 415).
HEADERS = {
    "User-Agent": "provo/1 (+https://github.com/linkhash-ai)",
    "Content-Type": "application/json",
    "Accept": "application/json",
}
TIMEOUT = 20  # seconds


def node(url: str) -> Web3:
    """Return a web3 client for the node at `url`, with Provo's agent and timeout.

    It only reads, so it has none of web3's middleware, which is for sending transactions and would ask the node's
    chain id before every call.
    """
    from web3 import Web3

    if not str(url).startswith(("https://", "http://")):
        raise ValueError(f"not an http(s) RPC URL: {url}")
    return Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": TIMEOUT, "headers": HEADERS}), middleware=[])


def read[T](call: Callable[[], T]) -> T | None:
    """Return `call()`'s result, or None when the node hasn't seen the block or transaction yet.

    Raises RpcError for an error reply, and OSError (from requests) when the node can't be reached.
    """
    from web3.exceptions import BlockNotFound, TransactionNotFound, Web3RPCError

    try:
        return call()
    except (BlockNotFound, TransactionNotFound):
        return None
    except Web3RPCError as e:
        raise RpcError(str(e)) from e


def address(value: str) -> ChecksumAddress:
    """Return an address checksummed, as web3 takes it."""
    from web3 import Web3

    return Web3.to_checksum_address(value)


def hex0x(value: bytes) -> str:
    """Return bytes (a hash, a topic) as 0x-prefixed lowercase hex, as receipts record them."""
    from web3 import Web3

    return Web3.to_hex(value).lower()


def topic(signature: str) -> str:
    """Return an event's topic 0, the hash of its signature, such as `Transfer(address,address,uint256)`."""
    from web3 import Web3

    return Web3.to_hex(Web3.keccak(text=signature))


def word(value: int | str) -> str:
    """Return an address, hash or number as one 0x-prefixed 32-byte topic."""
    if isinstance(value, int):
        return "0x" + format(value, "064x")
    return "0x" + str(value).lower().removeprefix("0x").rjust(64, "0")


def signer_of_digest(digest: bytes, signature: bytes) -> str:
    """Return the checksummed address whose key signed a 32-byte digest.

    The signature is 65 bytes: r, s and v (27 or 28). Raises eth-keys' errors when it can't be read.
    """
    from eth_keys.datatypes import Signature

    r, s, v = int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:64], "big"), signature[64] - 27
    return Signature(vrs=(v, r, s)).recover_public_key_from_msg_hash(digest).to_checksum_address()


def uint(data: bytes | None) -> int:
    """Return a log's data as one unsigned integer (a Transfer's amount); no data is 0."""
    return int.from_bytes(bytes(data or b""), "big")


def tx_hash(value: object) -> str | None:
    """Return the value when it is a transaction's hash, or None: a node refuses to look anything else up."""
    return value if isinstance(value, str) and re.fullmatch("0x[0-9a-fA-F]{64}", value) else None
