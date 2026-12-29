"""A local JSON-RPC node for offline tests, answering from a function of the call: answer(method, params) returns the
result (None is a node that hasn't caught up), or raises NodeError for an error reply, or NodeRefuses for an HTTP one.
It records each call, so a test can check what was asked. Reached over HTTP at node.url, as a real node is, so the code
under test runs its own client end to end; like Mezo testnet's public node, it refuses a request that doesn't say its
body is JSON (415). With keep_alive it answers over HTTP/1.1 and keeps each connection for the next request, as a public
node does; node.counted.accepted says how many it took. down_url() is a node that can't be reached."""

import json
import socket
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler

from support.servers import CountingServer, Served


class NodeError(Exception):
    """Raised by an answer function: the node replies with a JSON-RPC error carrying this message."""


class NodeRefuses(Exception):
    """Raised by an answer function: the node answers with this HTTP status, as one that limits requests does (429)."""

    def __init__(self, status: int):
        super().__init__(status)
        self.status = status


class RpcNode(Served):
    def __init__(self, answer: Callable[[str, list], object], keep_alive: bool = False):
        self.answer = answer
        self.calls: list[tuple[str, list]] = []
        s = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1" if keep_alive else "HTTP/1.0"

            def log_message(self, format, *args):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if not str(self.headers.get("Content-Type", "")).startswith("application/json"):
                    self.send_response(415)  # Mezo's node: a JSON-RPC body says it's JSON, or isn't read
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                req = json.loads(body)
                method, params = req["method"], req.get("params") or []
                s.calls.append((method, params))
                try:
                    reply = {"result": s.answer(method, params)}
                except NodeRefuses as e:
                    self.send_response(e.status)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                except NodeError as e:
                    reply = {"error": {"code": -32000, "message": str(e)}}
                body = json.dumps({"jsonrpc": "2.0", "id": req["id"], **reply}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = self.counted = CountingServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    @property
    def methods(self) -> list[str]:
        return [m for m, _ in self.calls]


def down_url() -> str:
    """The URL of a port nothing listens on: connecting to it is refused, as for a node that's down."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    return f"http://127.0.0.1:{port}"
