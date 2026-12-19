"""Connections kept open to a service (HTTP/1.1 keep-alive): one pool for each address in this process, shared by
every sender of that address, so a payment's requests to an engine or a vault reuse a connection, and its TLS session,
rather than opening their own.

A request takes a connection no other request is using: one kept open and still good, else a new one. Once its answer
is read whole, the connection is kept for the next request (at most `KEPT` are), unless the service said it closes it.
One unused for `IDLE_SECONDS` is closed when next looked at. Nothing runs in the background.

When a reused connection fails before any of the answer arrived (the service had closed it as the request went out),
the request is sent once more, on a new connection. Never otherwise: not on a new connection, not after a timeout, not
once any of an answer has arrived.

Through a proxy (HTTP_PROXY, HTTPS_PROXY or the system's, unless NO_PROXY excepts the address), each request goes by
urllib, on a connection of its own. A redirect is never followed, there or here: the request carries the instance's
credentials, which another address mustn't be handed. It is answered as its own status.

An answer longer than `MAX_ANSWER_BYTES` is read no further and raises `AnswerTooLarge`.

A request's timeout is for all of it, from connecting to the last byte of its answer, here and through urllib: each
read from the service is given only the time left, so a service that sends its answer a byte at a time can't hold a
request past its time.
"""

from __future__ import annotations

import http.client
import io
import os
import select
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.response
from collections.abc import Callable

KEPT = 16  # connections kept open to one service, at most
IDLE_SECONDS = 60.0  # a connection unused this long is closed, not reused: under the services' own keep-alive time
MAX_ANSWER_BYTES = 4 * 1024 * 1024  # the most of an answer read: no answer of the protocol comes close


class AnswerTooLarge(http.client.HTTPException):
    """The service's answer was longer than the most a sender reads."""


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect answered as itself, never followed: the request's credentials stay with the address it was for."""

    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


def _read(answer: http.client.HTTPResponse | urllib.response.addinfourl, max_bytes: int) -> bytes:
    """Return the whole answer, if it is no longer than max_bytes.

    Raises:
        AnswerTooLarge: It is longer.
        http.client.IncompleteRead: It was cut off before the length it said.
    """
    data = bytearray()
    while chunk := answer.read(min(64 * 1024, max_bytes + 1 - len(data))):
        data += chunk
        if len(data) > max_bytes:
            raise AnswerTooLarge(f"an answer of more than {max_bytes} bytes")
    left = getattr(answer, "length", None)
    if left:
        raise http.client.IncompleteRead(bytes(data), left)
    return bytes(data)


class _NothingBack(http.client.RemoteDisconnected):
    """The service closed the connection before any of its answer arrived."""


def _left(deadline: float) -> float:
    """The seconds left before a deadline (time.monotonic()'s), or TimeoutError when none are."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("the request's time ran out")
    return left


class _Until(io.RawIOBase):
    """A socket read until a deadline: each read is given only the time left, so the whole answer is bounded.

    It holds the socket's own file open in its place until it is closed, as an answer's file does: the socket stays
    open for the answer to be read even once its connection is closed."""

    def __init__(self, sock: socket.socket, held: io.IOBase, deadline: float) -> None:
        super().__init__()
        self._sock, self._held, self._deadline = sock, held, deadline

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: memoryview | bytearray) -> int:  # type: ignore[override]
        self._sock.settimeout(_left(self._deadline))
        return self._sock.recv_into(buffer)

    def close(self) -> None:
        if not self.closed:
            self._held.close()
        super().close()


class _Answer(http.client.HTTPResponse):
    """An answer read until a deadline, whose first bytes are waited for on their own: closed before any arrive, it is
    _NothingBack."""

    def __init__(
        self,
        sock: socket.socket,
        debuglevel: int = 0,
        method: str | None = None,
        url: str | None = None,
        *,
        deadline: float | None = None,
    ) -> None:
        super().__init__(sock, debuglevel, method, url)
        if deadline is not None:  # read until the deadline, in place of the socket's own file
            self.fp = io.BufferedReader(_Until(sock, self.fp, deadline))

    def begin(self) -> None:
        try:
            arrived = self.fp.peek(1)
        except (ConnectionError, ssl.SSLEOFError) as e:
            raise _NothingBack("closed before answering") from e
        if not arrived:
            raise _NothingBack("closed before answering")
        super().begin()


class _SendAgain(Exception):
    """A reused connection the service had closed, with nothing of an answer back: the request may go once more."""


def _answers_until(deadline: float) -> Callable[..., _Answer]:
    """What a connection reads one request's answer with: an _Answer read until the request's deadline."""

    def answer(sock: socket.socket, *args: object, **kwargs: object) -> _Answer:
        return _Answer(sock, *args, deadline=deadline, **kwargs)  # type: ignore[arg-type]

    return answer


def _connection_until(
    made: type[http.client.HTTPConnection], deadline: float
) -> Callable[..., http.client.HTTPConnection]:
    """What urllib makes its connection with, for one request: one whose answers are read until the deadline."""

    def connection(*args: object, **kwargs: object) -> http.client.HTTPConnection:
        found = made(*args, **kwargs)  # type: ignore[arg-type]
        found.response_class = _answers_until(deadline)  # type: ignore[assignment]
        return found

    return connection


class _HttpUntil(urllib.request.HTTPHandler):
    """urllib's handler for http, its answers read until the request's deadline."""

    def __init__(self, deadline: float) -> None:
        super().__init__()
        self._deadline = deadline

    def http_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(_connection_until(http.client.HTTPConnection, self._deadline), req)  # type: ignore[arg-type]


class _HttpsUntil(urllib.request.HTTPSHandler):
    """urllib's handler for https, its answers read until the request's deadline."""

    def __init__(self, deadline: float) -> None:
        super().__init__()
        self._deadline = deadline

    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        made = _connection_until(http.client.HTTPSConnection, self._deadline)
        return self.do_open(made, req, context=self._context)  # type: ignore[arg-type,attr-defined]


class Connections:
    """Connections to the service at url (http or https; a path in it is what each request's path goes under)."""

    def __init__(self, url: str) -> None:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("a service's address is an http or https URL")
        self.url = url.rstrip("/")
        self._https, self._host, self._port = parts.scheme == "https", parts.hostname, parts.port
        self._under = parts.path.rstrip("/")
        self._proxied = _proxied(parts)
        self._idle: list[tuple[http.client.HTTPConnection, float]] = []  # each with when it was last used
        self._lock = threading.Lock()
        self._pid = os.getpid()

    def request(
        self,
        method: str,
        path: str,
        body: bytes | None,
        headers: dict,
        timeout: float,
        max_bytes: int = MAX_ANSWER_BYTES,
    ) -> tuple[int, bytes]:
        """Return the service's answer, whatever its status: (status, body).

        Args:
            method: The HTTP method.
            path: The path, with its query.
            body: The body's bytes, or None.
            headers: The request's headers.
            timeout: Seconds the whole request is given, to the last byte of its answer.
            max_bytes: The most of an answer read.

        Raises:
            OSError: The service can't be reached, doesn't answer in time or hangs up.
            http.client.HTTPException: It answers what isn't HTTP, or more than max_bytes (AnswerTooLarge).
        """
        deadline = time.monotonic() + timeout
        if self._proxied:
            return self._through_urllib(method, path, body, headers, deadline, max_bytes)
        connection, reused = self._take(deadline)
        target = self._under + path
        try:
            return self._exchange(connection, reused, method, target, body, headers, deadline, max_bytes)
        except _SendAgain:
            return self._exchange(self._new(deadline), False, method, target, body, headers, deadline, max_bytes)

    def close(self) -> None:
        """Close the connections kept open now."""
        with self._lock:
            _close_all(self._idle)

    def _exchange(
        self,
        connection: http.client.HTTPConnection,
        reused: bool,
        method: str,
        target: str,
        body: bytes | None,
        headers: dict,
        deadline: float,
        max_bytes: int,
    ) -> tuple[int, bytes]:
        connection.response_class = _answers_until(deadline)  # type: ignore[assignment]
        try:
            if connection.sock is not None:  # kept open: what is sent on it is given the time left
                connection.sock.settimeout(_left(deadline))
            connection.request(method, target, body=body, headers=headers)
        except ConnectionError as e:  # on a reused connection: the service had closed it, and took none of this
            connection.close()
            if reused:
                raise _SendAgain from e
            raise
        except BaseException:
            connection.close()
            raise
        try:
            answer = connection.getresponse()
        except _NothingBack as e:  # closed before any of an answer arrived
            connection.close()
            if reused:
                raise _SendAgain from e
            raise http.client.RemoteDisconnected("closed before answering") from None
        except BaseException:
            connection.close()
            raise
        try:
            data = _read(answer, max_bytes)
        except BaseException:  # an answer too long is dropped with its connection, the rest of it unread
            connection.close()
            raise
        if answer.will_close:
            connection.close()
        else:
            self._give_back(connection)
        return answer.status, data

    def _take(self, deadline: float) -> tuple[http.client.HTTPConnection, bool]:
        """Return a connection kept open and still good (reused), else a new one."""
        now = time.monotonic()
        with self._lock:
            if self._pid != os.getpid():  # a forked process: the connections are its parent's, not its own
                self._idle.clear()
                self._pid = os.getpid()
            while self._idle:
                connection, since = self._idle.pop()  # the one used last
                if now - since < IDLE_SECONDS and _open(connection):
                    return connection, True
                connection.close()
        return self._new(deadline), False

    def _give_back(self, connection: http.client.HTTPConnection) -> None:
        with self._lock:
            if len(self._idle) < KEPT and self._pid == os.getpid():
                self._idle.append((connection, time.monotonic()))
                return
        connection.close()

    def _new(self, deadline: float) -> http.client.HTTPConnection:
        """A new connection, not yet open: it is given the time left to connect."""
        made = http.client.HTTPSConnection if self._https else http.client.HTTPConnection
        return made(self._host, self._port, timeout=_left(deadline))

    def _through_urllib(
        self, method: str, path: str, body: bytes | None, headers: dict, deadline: float, max_bytes: int
    ) -> tuple[int, bytes]:
        request = urllib.request.Request(self.url + path, data=body, method=method, headers=headers)  # noqa: S310 (http(s) only, checked above)
        # urllib's own handlers, the proxy's among them (read from the environment now), but no redirects, and its
        # answers read until the request's deadline
        opener = urllib.request.build_opener(_NoRedirects(), _HttpUntil(deadline), _HttpsUntil(deadline))
        try:
            with opener.open(request, timeout=_left(deadline)) as reply:
                return reply.status, _read(reply, max_bytes)
        except urllib.error.HTTPError as e:  # an error's status, or a redirect's, never followed
            with e:  # its answer's connection, closed once read
                return e.code, _read(e, max_bytes)


def pool(url: str) -> Connections:
    """Return this process's one pool of connections to the service at url, made when first asked for."""
    key = url.rstrip("/")
    with _registry:
        found = _pools.get(key)
        if found is None:
            found = _pools[key] = Connections(url)
        return found


def close_connections() -> None:
    """Close every connection this process keeps open to any service. A pool asked again opens its connections again."""
    with _registry:
        pools = list(_pools.values())
    for each in pools:
        each.close()


_pools: dict[str, Connections] = {}
_registry = threading.Lock()


def _open(connection: http.client.HTTPConnection) -> bool:
    """Return whether a kept connection is still open: nothing waits to be read on it, as nothing should between
    answers (the service closing it makes it readable)."""
    sock = connection.sock
    if sock is None:
        return False
    try:
        if hasattr(select, "poll"):
            poller = select.poll()
            poller.register(sock, select.POLLIN)
            return not poller.poll(0)
        return not select.select([sock], [], [], 0)[0]
    except (OSError, ValueError):
        return False


def _proxied(parts: urllib.parse.SplitResult) -> bool:
    """Return whether urllib sends a request for this address through a proxy."""
    if parts.scheme not in urllib.request.getproxies():
        return False
    return not urllib.request.proxy_bypass(parts.netloc.rpartition("@")[2])


def _close_all(idle: list) -> None:
    while idle:
        idle.pop()[0].close()
