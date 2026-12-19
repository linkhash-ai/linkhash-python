"""Read at most a limit of a seller's reply on the URL rails (x402, MPP), both the unpaid and the paid one.

The limit is 64 MiB unless the call gives `provo.http(url, max_bytes=...)`. The rest is left unread and the reply is
marked truncated. A seller can't make the payer read without end, and a server paying on others' behalf reads no
more than it passes on.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # each comes with an extra: requests with x402's, httpx with the rails'
    import httpx
    import requests

TRUNCATED = "provo_truncated"  # set to True on a response cut short
DEFAULT_MAX_BYTES = 64 * 2**20  # the most of a seller's reply read when the call gives no limit
_AT_MOST: ContextVar[int] = ContextVar("provo_reading_at_most", default=DEFAULT_MAX_BYTES)


@contextmanager
def reading_at_most(limit: int | None) -> Iterator[None]:
    """Read a seller's reply up to `limit` bytes while open (None for the default)."""
    token = _AT_MOST.set(DEFAULT_MAX_BYTES if limit is None else limit)
    try:
        yield
    finally:
        _AT_MOST.reset(token)


def request(session: requests.Session, method: str, url: str, **options: Any) -> requests.Response:
    """Send a request with requests and read its reply up to the limit."""
    limit = _AT_MOST.get()
    response = session.request(method, url, stream=True, **options)
    try:
        data = response.raw.read(limit + 1, decode_content=True)
    finally:
        response.close()
    # set requests' own fields as it does once a body is read; its type stubs don't name _content_consumed
    response._content, response._content_consumed = data[:limit], True  # pyright: ignore[reportAttributeAccessIssue]
    setattr(response, TRUNCATED, len(data) > limit)
    return response


async def arequest(client: httpx.AsyncClient, method: str, url: str, **options: Any) -> httpx.Response:
    """Send a request with httpx and read its reply up to the limit."""
    limit = _AT_MOST.get()
    response = await client.send(client.build_request(method, url, **options), stream=True)
    data = bytearray()
    try:
        async for chunk in response.aiter_bytes():
            data += chunk
            if len(data) > limit:
                break
    finally:
        await response.aclose()
    response._content = bytes(data[:limit])
    setattr(response, TRUNCATED, len(data) > limit)
    return response
