"""A stand-in for a service an engine's or a vault's client reaches: HTTP/1.1, answering JSON, counting the
connections it is reached through and keeping each request's path as it arrived. Its ways of misbehaving are the ones
a client must live with: closing a connection left idle (its own keep-alive time), hanging up on a request with no
answer, hanging up partway through an answer, answering too late, closing each connection after its answer,
answering what isn't JSON, sending the request elsewhere (a redirect, to its own /elsewhere), answering far more
than any service of ours would (LARGE: large_bytes of JSON), answering a byte at a time, each in less than a
request's timeout but all of them in more (DRIP: drip_seconds between bytes, its status line and headers too), and
answering JSON nested far deeper than any answer is (DEEP). Each request's Authorization header is kept too.
certificate: a PEM file with its certificate and key, to serve https with (its url is then https://localhost)."""

import json
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ANSWER, HANG_UP, HANG_UP_PARTWAY, LATE, AND_CLOSE, NOT_JSON, REDIRECT, LARGE, DRIP, DEEP = (
    "answer",
    "hang up",
    "hang up partway",
    "late",
    "and close",
    "not json",
    "redirect",
    "large",
    "drip",
    "deep",
)


class HttpService:
    def __init__(
        self,
        *,
        keep_alive_seconds: float | None = None,
        late_seconds: float = 1.0,
        status: int = 200,
        large_bytes: int = 5 * 1024 * 1024,
        drip_seconds: float = 0.2,
        certificate: str | None = None,
    ):
        self.connections = 0  # opened to it
        self.closed = 0  # of those, the ones that have ended
        self.received: list[str] = []  # each request's path (a proxy's: the whole address), as it arrived
        self.answered: list[str] = []  # of those, the ones whose whole answer has been written
        self.authorized: list[str | None] = []  # each request's Authorization header, as it arrived
        self.large_bytes, self.drip_seconds = large_bytes, drip_seconds
        self.always = ANSWER  # how it answers each request, unless told otherwise for the next
        self.late_seconds, self.status = late_seconds, status
        self._next: list[str] = []
        self._lock = threading.Lock()
        service = self

        class Handler(_Handler):
            timeout = keep_alive_seconds  # an idle connection is closed after this long (None: kept open)

            def __init__(self, *args, **kwargs):
                self.service = service
                super().__init__(*args, **kwargs)

        self.server = _Server(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        if certificate is not None:
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(certificate)
            # the handshake waits for the first read, on the connection's own thread: a client that ends it, or that
            # speaks no TLS at all, stops nothing else
            self.server.socket = tls.wrap_socket(self.server.socket, server_side=True, do_handshake_on_connect=False)
            self.url = f"https://localhost:{self.port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def then(self, *ways: str) -> None:
        """How it answers the next requests, one way each, before it goes back to `always`."""
        with self._lock:
            self._next.extend(ways)

    def wait_until_closed(self, count: int, seconds: float = 2.0) -> int:
        """The number of connections that have ended, once it reaches count or the time is up."""
        ends = time.monotonic() + seconds
        while self.closed < count and time.monotonic() < ends:
            time.sleep(0.01)
        return self.closed

    def wait_until_answered(self, path: str, count: int, seconds: float = 2.0) -> int:
        """How many requests for path have been answered in full, once it reaches count or the time is up."""
        ends = time.monotonic() + seconds
        while self.answered.count(path) < count and time.monotonic() < ends:
            time.sleep(0.005)
        return self.answered.count(path)

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def _arrived(self, path: str, authorization: str | None) -> str:
        with self._lock:
            self.received.append(path)
            self.authorized.append(authorization)
            return self._next.pop(0) if self._next else self.always

    def _counted(self, opened: bool) -> None:
        with self._lock:
            if opened:
                self.connections += 1
            else:
                self.closed += 1


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64  # many connections at once

    def handle_error(self, request, client_address):  # a client that left before a late answer: nothing to say
        pass


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    service: HttpService

    def setup(self):
        super().setup()
        self.service._counted(opened=True)

    def finish(self):
        try:
            super().finish()
        finally:
            self.service._counted(opened=False)

    def do_GET(self):
        self._answer()

    def do_POST(self):
        self._answer()

    def log_message(self, format, *args):  # quiet: the tests say what matters
        pass

    def _answer(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        way = self.service._arrived(self.path, self.headers.get("Authorization"))
        if way == REDIRECT:
            self.send_response(307)
            self.send_header("Location", f"http://127.0.0.1:{self.service.port}/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if way == HANG_UP:
            self.close_connection = True
            return
        if way == HANG_UP_PARTWAY:  # the status and headers, then 5 bytes of the 100 they promise
            self.wfile.write(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 100\r\n\r\n{"n":')
            self.wfile.flush()
            self.close_connection = True
            return
        if way == DRIP:
            self._drip(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 12\r\n\r\n{"a":"xxxx"}')
            return
        if way == LATE:
            time.sleep(self.service.late_seconds)
        body = b"not json" if way == NOT_JSON else json.dumps({"n": len(self.service.received)}).encode()
        if way == LARGE:
            body = json.dumps({"filler": "x" * self.service.large_bytes}).encode()
        if way == DEEP:
            body = b"[" * 200_000 + b"]" * 200_000
        self.send_response(self.service.status)
        self.send_header("Content-Type", "text/plain" if way == NOT_JSON else "application/json")
        self.send_header("Content-Length", str(len(body)))
        if way == AND_CLOSE:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()
        with self.service._lock:
            self.service.answered.append(self.path)

    def _drip(self, answer: bytes) -> None:
        """The whole answer, a byte at a time, then the connection closed."""
        self.close_connection = True
        for byte in answer:
            try:
                self.wfile.write(bytes([byte]))
                self.wfile.flush()
            except OSError:  # the client gave up on it
                return
            time.sleep(self.service.drip_seconds)
