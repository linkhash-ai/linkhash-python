"""Read what a payer holds of a token on its chain, to explain a refused dry run.

When a facilitator's dry run fails (`simulation_failed`, which doesn't say why), the payer's balance is read once
through the network's RPC. Too little of the token is `insufficient_funds`; enough means the refusal was something
else. The balance is None when it can't be read: no RPC, a network this doesn't read (TON), or no answer.
"""

from __future__ import annotations

import json
import urllib.request
from typing import Any

from ..._internal._jsonrpc import read_reply, refusals_closed

TIMEOUT = 10


def holding(network: str, rpc: str | None, owner: str | None, asset: str | None) -> int | None:
    """Return `owner`'s balance of `asset` on `network`, in the token's smallest unit, or None if it can't be read."""
    if not (rpc and owner and asset):
        return None
    try:
        if network.startswith("eip155:"):
            return _evm(rpc, owner, asset)
        if network.startswith("solana:"):
            return _solana(rpc, owner, asset)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return None


def _call(rpc: str, method: str, params: list) -> Any:
    if not str(rpc).startswith(("https://", "http://")):
        raise ValueError(f"not an http(s) RPC URL: {rpc}")
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    request = urllib.request.Request(rpc, data=body, headers={"Content-Type": "application/json"})  # noqa: S310 (http(s) only, checked above)
    with refusals_closed(), urllib.request.urlopen(request, timeout=TIMEOUT) as reply:  # noqa: S310 (http(s), checked above)
        answer = json.loads(read_reply(reply))
    if "error" in answer:
        raise ValueError(str(answer["error"]))
    return answer["result"]


def _evm(rpc: str, owner: str, asset: str) -> int:
    data = "0x70a08231" + owner.lower().removeprefix("0x").rjust(64, "0")  # balanceOf(owner)
    return int(_call(rpc, "eth_call", [{"to": asset, "data": data}, "latest"]), 16)


def _solana(rpc: str, owner: str, mint: str) -> int:
    found = _call(rpc, "getTokenAccountsByOwner", [owner, {"mint": mint}, {"encoding": "jsonParsed"}])
    return sum(int(a["account"]["data"]["parsed"]["info"]["tokenAmount"]["amount"]) for a in found["value"])
