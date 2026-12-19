"""How the client reaches a policy engine or a vault: JSON over HTTP, or a function you give in its place (your own
transport: a proxy, mutual TLS, a test's stand-in).

    send(method, path, body bytes or None, headers) -> (status, parsed JSON or None)
"""

from __future__ import annotations

import http.client
import logging
from collections.abc import Callable
from typing import Any

from linkhash.core.errors import EngineUnavailable
from linkhash.core.parse import parse_strict

from ._connections import MAX_ANSWER_BYTES, pool

log = logging.getLogger("linkhash.core")

# A transport, as the clients take one: (method, path, body bytes or None, headers) -> (status, parsed JSON or None).
type Send = Callable[[str, str, bytes | None, dict], tuple[int, Any]]


class HttpSender:
    """Sends a request over HTTP to the service at an address, on this process's pool of connections to it.

    A service that can't be reached, doesn't answer in time, hangs up, answers more than `max_bytes`, or answers what
    isn't JSON with a status under 400 raises `EngineUnavailable`: nothing was decided. Its JSON is read strictly (no
    duplicate member, nested no deeper than the library's limit): anything else is no answer. Only the method and the
    path without its query are ever logged, never a header or a body.

    Args:
        url: The service's address.
        timeout: Seconds each request is waited on, all of it: from sending it to the last byte of its answer.
        max_bytes: The most of an answer read.
    """

    def __init__(self, url: str, timeout: float, *, max_bytes: int = MAX_ANSWER_BYTES) -> None:
        self._timeout, self._max_bytes = timeout, max_bytes
        self._connections = pool(url)

    def __call__(self, method: str, path: str, body: bytes | None, headers: dict) -> tuple[int, Any]:
        """Send one request.

        Args:
            method: The HTTP method.
            path: The path, with its query.
            body: The body's bytes, or None.
            headers: The request's headers.

        Returns:
            `(status, the answer's JSON)`; None for an error's answer that isn't JSON.

        Raises:
            EngineUnavailable: No usable answer came back.
        """
        where = path.partition("?")[0]
        try:
            status, data = self._connections.request(
                method, path, body, {"Content-Type": "application/json", **headers}, self._timeout, self._max_bytes
            )
        except (OSError, http.client.HTTPException) as e:  # unreachable, timed out, hung up, too long
            log.debug("%s %s: no answer (%s)", method, where, type(e).__name__)
            raise EngineUnavailable(f"{method} {where}: {type(e).__name__}") from None
        try:
            return status, parse_strict(data)
        except ValueError as e:  # not JSON: an answer it can't go on, or an error with no body of its own
            if status < 400:
                raise EngineUnavailable(f"{method} {where}: {type(e).__name__}") from None
            return status, None

    def close(self) -> None:
        """Close the connections kept open to this sender's service."""
        self._connections.close()


def http_sender(url: str, timeout: float, *, max_bytes: int = MAX_ANSWER_BYTES) -> HttpSender:
    """Return a transport over HTTP to the service at `url`.

    Args:
        url: The service's address.
        timeout: Seconds each request is waited on, from sending it to the last byte of its answer.
        max_bytes: The most of an answer read.
    """
    return HttpSender(url, timeout, max_bytes=max_bytes)
