"""A stand-in that answers an httpx.Request (as one behind httpx.MockTransport does), served over HTTP on this
machine instead, for integration tests: served(app, base) gives (its URL, the server, to shut down). A request to
<its URL><path> reaches app as a request to <base><path>, so the stand-in reads it as it does behind a
mock transport."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import httpx


def served(app, base: str) -> tuple[str, ThreadingHTTPServer]:
    prefix = urlsplit(base).path.rstrip("/")

    class H(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def _answer(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            path = self.path.removeprefix(prefix)
            r = app(httpx.Request(self.command, base.rstrip("/") + path, headers=dict(self.headers), content=body))
            data = r.content
            self.send_response(r.status_code)
            for k, v in r.headers.items():
                if k.lower() not in ("content-length", "transfer-encoding"):
                    self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_PUT = do_DELETE = _answer

    server = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}{prefix}", server
