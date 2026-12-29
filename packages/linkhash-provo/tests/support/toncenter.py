"""A stand-in for toncenter's v3 API, through which TON is read."""

import json
import threading
import urllib.parse
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler

from support.rpc_node import NodeRefuses
from support.servers import CountingServer


def toncenter(answer: Callable[[str, dict], dict], keep_alive: bool = False) -> tuple[str, list, CountingServer]:
    """Serve GET /api/v3/<path>?<params>, and POST with params as its JSON body, answered by answer(path, params).

    keep_alive: over HTTP/1.1, keeping each connection for the next request, as toncenter does.
    An answer may raise NodeRefuses, for an HTTP error.
    Returns its URL, every ask as (path, params, the API key sent), and the server, to stop."""
    asked: list = []

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1" if keep_alive else "HTTP/1.0"

        def log_message(self, format, *args):
            pass

        def do_GET(self):
            url = urllib.parse.urlsplit(self.path)
            params = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
            self._answer(url.path, params)

        def do_POST(self):
            self._answer(self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"]))))

        def _answer(self, path, params):
            asked.append((path, params, self.headers.get("X-API-Key")))
            try:
                status, said = 200, answer(path.removeprefix("/api/v3"), params)
            except NodeRefuses as e:
                status, said = e.status, {}
            raw = json.dumps(said).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = CountingServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}/api/v3", asked, server
