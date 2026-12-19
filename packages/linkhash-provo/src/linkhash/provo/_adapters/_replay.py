"""Replay a 402 already in hand to a rail's SDK as the answer to its first, unpaid request.

`pay()` and `quote()` ask the merchant once, then let each SDK read that answer and choose what it would pay; only
the paid request goes to the merchant. So a quote reads every rail from one answer, and `pay(quote)` signs exactly
the quoted terms. The replay sits under each payment transport and answers only while armed (`replaying()`), only
the matching method and URL, and only once.
"""

from __future__ import annotations

import contextvars
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

    import httpx
    import requests
    from requests.adapters import HTTPAdapter

# what a replayed answer can't carry as it was: the body below is the decoded one, its length its own
_DROPPED = frozenset({"content-encoding", "content-length", "transfer-encoding"})


class _Headers:
    """An answer's headers, read as requests' and httpx's are: case-insensitive `get()`, and httpx's `get_list()`."""

    def __init__(self, items: Iterable[tuple[str, str]]) -> None:
        self.items = tuple(items)

    def get(self, name: str, default: str | None = None) -> str | None:
        found = self.get_list(name)
        return ", ".join(found) if found else default

    def get_list(self, name: str) -> list[str]:
        return [v for k, v in self.items if k.lower() == name.lower()]


@dataclass(frozen=True)
class Answer:
    """The merchant's answer to one unpaid request, readable like a response (`status_code`, `headers`, `content`).

    It records the request it answers and when it arrived, since an x402 offer's expiry counts from then.
    """

    method: str
    url: str
    status_code: int
    header_items: tuple
    content: bytes
    received_at: datetime

    @property
    def headers(self) -> _Headers:
        return _Headers(self.header_items)

    def replayed_headers(self) -> list[tuple[str, str]]:
        return [(k, v) for k, v in self.header_items if k.lower() not in _DROPPED]


def answer_of(response: httpx.Response | requests.Response | Answer | None) -> Answer | None:
    """Return a requests or httpx response as an Answer received now (call it as the response arrives).

    An Answer is returned as is. None when there is nothing to replay: no response, or one that followed a redirect,
    since an SDK's request goes to the first URL.
    """
    if isinstance(response, Answer):
        return response
    if response is None or getattr(response, "history", None):
        return None
    request = getattr(response, "request", None)
    if request is None:
        return None
    headers: Any = response.headers  # requests' or httpx's
    items = headers.multi_items() if hasattr(headers, "multi_items") else list(headers.items())
    method, url = str(request.method).upper(), str(request.url)
    return Answer(method, url, response.status_code, tuple(items), response.content, datetime.now(UTC))


_ARMED: contextvars.ContextVar[dict | None] = contextvars.ContextVar("provo_replay", default=None)


@contextmanager
def replaying(answer: Answer | None) -> Iterator[None]:
    """While open, answer the first request for the answer's method and URL with it, without sending it.

    Only a 402 is replayed; otherwise every request is sent.
    """
    if answer is None or answer.status_code != 402:
        yield
        return
    token = _ARMED.set({"answer": answer, "used": False})
    try:
        yield
    finally:
        _ARMED.reset(token)


def take(method: str, url: str) -> Answer | None:
    """Return the armed answer if it matches this request and hasn't been used, else None (send the request)."""
    armed = _ARMED.get()
    if armed is None or armed["used"]:
        return None
    answer = armed["answer"]
    if answer.method != str(method).upper() or answer.url != str(url):
        return None
    armed["used"] = True
    return answer


def answered_at() -> datetime | None:
    """Return when the answer replayed in this call arrived, or None when none was replayed."""
    armed = _ARMED.get()
    return armed["answer"].received_at if armed is not None and armed["used"] else None


def requests_adapter() -> type[HTTPAdapter]:
    """A requests HTTPAdapter that answers an armed request from its answer, for x402's adapter to send through."""
    import io

    from requests.adapters import HTTPAdapter
    from urllib3 import HTTPHeaderDict
    from urllib3.response import HTTPResponse

    class ReplayAdapter(HTTPAdapter):
        def send(
            self,
            request: requests.PreparedRequest,
            stream: bool = False,
            timeout: float | tuple[float, float] | tuple[float, None] | None = None,
            verify: bool | str = True,
            cert: bytes | str | tuple[bytes | str, bytes | str] | None = None,
            proxies: Mapping[str, str] | None = None,
        ) -> requests.Response:
            answer = take(request.method or "", request.url or "")
            if answer is None:
                return super().send(request, stream=stream, timeout=timeout, verify=verify, cert=cert, proxies=proxies)
            raw = HTTPResponse(
                body=io.BytesIO(answer.content),
                headers=HTTPHeaderDict([*answer.replayed_headers(), ("content-length", str(len(answer.content)))]),
                status=answer.status_code,
                preload_content=False,
                decode_content=False,
            )
            return self.build_response(request, raw)

    return ReplayAdapter


def replay_transport(inner: httpx.AsyncBaseTransport) -> httpx.AsyncBaseTransport:
    """Return an httpx transport that answers an armed request from its answer, else sends it through `inner`."""
    import httpx

    class ReplayTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            answer = take(request.method, str(request.url))
            if answer is None:
                return await inner.handle_async_request(request)
            return httpx.Response(
                answer.status_code, headers=answer.replayed_headers(), content=answer.content, request=request
            )

        async def aclose(self) -> None:
            await inner.aclose()

    return ReplayTransport()
