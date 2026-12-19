"""A node's redirect is followed only on the same host: a request's headers go with it when urllib follows one, and
toncenter's API key is one of them. Every read of a node (JSON-RPC, and toncenter's API) goes through one client that
refuses the rest; json_rpc() shows it. Against local stand-ins: one that redirects, and another host it points at (on
this machine, another port is another origin)."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from support.servers import stop

from linkhash.provo.services import json_rpc


class _Host:
    """A stand-in host: answers GET and POST with {"ok": true} and a JSON-RPC result, or redirects to `to` (a path on
    itself, or another URL). Keeps the API key of each request it is sent."""

    def __init__(self, to: str | None = None) -> None:
        self.to, self.keys = to, []
        host = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def answer(self):
                host.keys.append(self.headers.get("X-API-Key"))
                if host.to is not None and not self.path.startswith("/after"):
                    self.send_response(302)
                    self.send_header("Location", host.to)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                raw = json.dumps({"ok": True, "jsonrpc": "2.0", "id": 1, "result": "0x1"}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = answer

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"


@pytest.fixture
def hosts():
    made: list[_Host] = []

    def host(to: str | None = None) -> _Host:
        made.append(_Host(to))
        return made[-1]

    yield host
    for h in made:
        stop(h.server)


def test_a_redirect_to_another_host_is_refused_and_nothing_reaches_it(hosts):
    """Catches what was sent to the node, toncenter's API key among it, carried to whatever host a redirect names."""
    elsewhere = hosts()
    redirecting = hosts(to=elsewhere.url + "/after")
    with pytest.raises(OSError, match="refused a redirect to another host"):
        json_rpc(redirecting.url, "eth_blockNumber", [])
    assert len(redirecting.keys) == 1 and elsewhere.keys == []


def test_a_redirect_on_the_same_host_is_followed(hosts):
    same = hosts(to="/after")
    assert json_rpc(same.url, "eth_blockNumber", []) == "0x1"
    assert len(same.keys) == 2
