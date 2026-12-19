"""A JSON-RPC call of the tests' own, for live tests that read a chain or ask a testnet's faucet: the result, or
RuntimeError for an error reply. Not Provo's client, so a live test never checks Provo's lookups with themselves."""

import httpx


def json_rpc(url: str, method: str, params: list):
    r = httpx.post(url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=30)
    r.raise_for_status()
    reply = r.json()
    if "error" in reply:
        raise RuntimeError(reply["error"])
    return reply.get("result")
