"""Minimal JSON-RPC and toncenter clients for reading Solana and TON.

Used by `resolve()` and `check_on_chain()`, so every caller sends the same request and reads the reply the same way;
each caller decides what an error means for it. EVM chains are read through web3.py instead. Provo uses no SDK here
because solana-py lacks `isBlockhashValid` and is async only, and pytoniq reads liteservers, which would leave Provo
decoding jetton transfers from raw messages.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from typing import IO, TYPE_CHECKING, Any

from linkhash.core.errors import LinkHashError

if TYPE_CHECKING:
    from collections.abc import Iterator
    from http.client import HTTPMessage

# Public nodes refuse urllib's default "Python-urllib/x.y" agent (HTTP 403).
HEADERS = {
    "User-Agent": "provo/1 (+https://github.com/linkhash-ai)",
    "Accept": "application/json",
    "Content-Type": "application/json",
}
TIMEOUT = 20  # seconds
MAX_REPLY_BYTES = 16 * 2**20  # a longer reply is refused, not read to the end


class _SameOrigin(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only on the same scheme, host and port, or from http to https on the same host: a request's
    headers go with it when it is redirected, the toncenter API key among them, and must not reach another host."""

    def redirect_request(
        self, req: urllib.request.Request, fp: IO[bytes], code: int, msg: str, headers: HTTPMessage, newurl: str
    ) -> urllib.request.Request | None:
        if not _same_origin(req.full_url, newurl):
            raise urllib.error.URLError(
                f"refused a redirect to another host ({str(urllib.parse.urlsplit(newurl).hostname)[:80]}): what was "
                "sent to the node isn't sent elsewhere"
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _same_origin(old: str, new: str) -> bool:
    a, b = urllib.parse.urlsplit(old), urllib.parse.urlsplit(new)
    default = {"http": 80, "https": 443}
    try:
        port_a, port_b = a.port or default.get(a.scheme), b.port or default.get(b.scheme)
    except ValueError:  # a port that isn't a number
        return False
    if a.hostname is None or a.hostname != b.hostname:
        return False
    if (a.scheme, port_a) == (b.scheme, port_b):
        return True
    return (a.scheme, port_a, b.scheme, port_b) == ("http", 80, "https", 443)  # an upgrade, on the default ports


_OPENER = urllib.request.build_opener(_SameOrigin())


class RpcError(LinkHashError):
    """Raised when a node answers with a JSON-RPC error."""


class ReplyTooLong(OSError):
    """Raised when a node's reply is longer than the limit; it is treated like a node that can't be reached."""


def json_rpc(url: str, method: str, params: list) -> Any:
    """Make one JSON-RPC call and return its result.

    Args:
        url: The node's http(s) URL.
        method: The JSON-RPC method.
        params: The method's parameters.

    Returns:
        The result, or None when the node has none (as a node behind the chain answers for a new transaction).

    Raises:
        RpcError: The node answered with an error.
        ReplyTooLong: The reply is longer than 16 MiB. A subclass of OSError.
        OSError: The node can't be reached.
        ValueError: The URL isn't http(s), or the reply isn't a JSON-RPC object.
    """
    if not str(url).startswith(("https://", "http://")):
        raise ValueError(f"not an http(s) RPC URL: {url}")
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    request = urllib.request.Request(url, data=body, headers=HEADERS)  # noqa: S310 (http(s) only, checked above)
    with refusals_closed(), _OPENER.open(request, timeout=TIMEOUT) as r:
        reply = json.loads(read_reply(r))
    if not isinstance(reply, dict):
        raise ValueError("the node's reply isn't a JSON-RPC object")
    if "error" in reply:
        raise RpcError(str(reply["error"]))
    return reply.get("result")


def toncenter_get(base: str, path: str, params: dict, api_key: str | None) -> dict:
    """GET a path from toncenter's v3 API, with the API key when there is one, and return the parsed JSON.

    Raises OSError, ReplyTooLong or ValueError as `json_rpc()` does.
    """
    if not str(base).startswith(("https://", "http://")):
        raise ValueError(f"not an http(s) toncenter URL: {base}")
    headers = {**HEADERS, **({"X-API-Key": api_key} if api_key else {})}
    request = urllib.request.Request(f"{base.rstrip('/')}{path}?{urllib.parse.urlencode(params)}", headers=headers)  # noqa: S310 (http(s) only, checked above)
    with (
        refusals_closed(),
        _OPENER.open(request, timeout=TIMEOUT) as r,
    ):  # never redirected to another host, with its key
        return json.loads(read_reply(r))


@contextmanager
def refusals_closed() -> Iterator[None]:
    """Close the connection of an HTTP error raised inside, such as a node's 429, and let the error through.

    urllib raises an error's answer with its connection still open, for its body to be read; no caller here reads it."""
    try:
        yield
    except urllib.error.HTTPError as e:
        e.close()
        raise


def read_reply(response: Any, limit: int = MAX_REPLY_BYTES) -> bytes:
    """Read a node's reply body from an open urllib response, at most `limit` bytes.

    Raises ReplyTooLong for a longer body, after reading at most one byte past the limit.
    """
    body = response.read(limit + 1)
    if len(body) > limit:
        raise ReplyTooLong(f"the node's reply is longer than {limit:,} bytes: not read")
    return body
