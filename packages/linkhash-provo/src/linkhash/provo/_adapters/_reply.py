"""`Reply`: a payment's response (`p.response`), read the same way on every rail.

Each rail wraps what its client returned: an HTTP response (requests or httpx), an MCP tool's result (UCP over MCP),
or your own value (a card step's answer, or what you set in your own block).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Protocol, TypeGuard

from ._reading import TRUNCATED


class Reply:
    """What a payment's request got back (`p.response`), with the same interface on every rail.

    This base class holds your own value: your card step's answer, or what you set in your own `payment()` block.
    Rails return subclasses for HTTP responses and MCP results.

    Attributes:
        raw: The client's own object, for anything this class doesn't expose. None when no reply came.
    """

    __slots__ = ("raw",)

    def __init__(self, raw: object = None) -> None:
        self.raw = raw

    @property
    def status_code(self) -> int | None:
        """The HTTP status; None for an MCP tool's result, your own value, or no reply."""
        return None

    @property
    def headers(self) -> Mapping[str, str]:
        """The HTTP headers; empty when the reply isn't HTTP."""
        return {}

    @property
    def content(self) -> bytes:
        """The body as bytes: your value's text, or its JSON when it's a dict or list."""
        raw = self.raw
        if isinstance(raw, bytes):
            return raw
        if isinstance(raw, str):
            return raw.encode()
        if isinstance(raw, (dict, list)):
            return json.dumps(raw).encode()
        return b""

    @property
    def text(self) -> str:
        """The body as text."""
        return self.content.decode("utf-8", "replace")

    @property
    def truncated(self) -> bool:
        """Whether the body was cut short at `provo.http(url, max_bytes=...)`, with the rest left unread."""
        return False

    def json(self) -> Any:
        """Return the body parsed as JSON.

        Raises:
            ValueError: No reply came, or the body isn't JSON.
        """
        raw = self.raw
        if raw is None:
            raise ValueError("no reply came: an error ended the request first (p.error says which)")
        if isinstance(raw, (dict, list)):
            return raw
        if isinstance(raw, (str, bytes)):
            return json.loads(raw)
        raise ValueError(f"this reply is a {type(raw).__name__}, not JSON: p.response.raw is what was given")

    def __repr__(self) -> str:
        return f"Reply({self.raw!r})"


class _HttpResponse(Protocol):
    """The parts of a requests or httpx Response that an HTTP reply reads."""

    @property
    def status_code(self) -> int: ...
    @property
    def headers(self) -> Mapping[str, str]: ...
    @property
    def content(self) -> bytes: ...
    @property
    def text(self) -> str: ...


class _HttpReply(Reply):
    __slots__ = ("_http",)

    def __init__(self, raw: _HttpResponse) -> None:
        super().__init__(raw)
        self._http = raw

    @property
    def status_code(self) -> int | None:
        return self._http.status_code

    @property
    def headers(self) -> Mapping[str, str]:
        return self._http.headers

    @property
    def content(self) -> bytes:
        return self._http.content

    @property
    def text(self) -> str:
        return self._http.text  # decoded by the client, with its charset

    @property
    def truncated(self) -> bool:
        return bool(getattr(self._http, TRUNCATED, False))

    def json(self) -> Any:
        return json.loads(self.content)


class _McpReply(Reply):
    __slots__ = ()

    @property
    def text(self) -> str:
        """The result's first text content."""
        for part in getattr(self.raw, "content", None) or []:
            text = getattr(part, "text", None)
            if isinstance(text, str):
                return text
        return ""

    @property
    def content(self) -> bytes:
        return self.text.encode()

    def json(self) -> Any:
        """Return the result's structured content (UCP's MCP binding), else its text parsed as JSON."""
        body = _structured_content(self.raw)
        return body if body is not None else json.loads(self.text)


def http_reply(raw: _HttpResponse) -> Reply:
    """Wrap a requests or httpx Response as a Reply."""
    return _HttpReply(raw)


def mcp_reply(raw: object) -> Reply:
    """Wrap an MCP tool's result, as UCP's MCP binding returns it, as a Reply."""
    return _McpReply(raw)


def reply_of(value: object) -> Reply:
    """Wrap a value Provo didn't make itself as a Reply.

    A Reply is returned as is, a requests or httpx Response becomes an HTTP reply, and anything else is your own
    value (None meaning no reply). Used for a card step's answer and for `p.response = ...` in your own block.
    """
    if isinstance(value, Reply):
        return value
    if _is_http(value):
        return _HttpReply(value)
    return Reply(value)


def _is_http(value: object) -> TypeGuard[_HttpResponse]:
    """Tell a requests or httpx Response by its class, so neither package needs to be installed."""
    kind = type(value)
    return kind.__name__ == "Response" and kind.__module__.split(".")[0] in ("requests", "httpx")


def mcp_object(result: object) -> Any:
    """Return an MCP tool result's structured content, else its first text content parsed as JSON, else None."""
    body = _structured_content(result)
    if body is not None:
        return body
    for part in getattr(result, "content", None) or []:
        text = getattr(part, "text", None)
        if isinstance(text, str):
            try:
                return json.loads(text)
            except ValueError:
                return None
    return None


def _structured_content(result: object) -> Any:
    body = getattr(result, "structured_content", None)
    return body if body is not None else getattr(result, "structuredContent", None)
