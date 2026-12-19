"""Local servers for the live checks' tests, reached as the real ones are: Stripe Issuing's and Lithic's list APIs
through the config's card.<issuer>.base_url, a UCP business's profile through its URL. Each records every request
it was sent (seen: method, path, Authorization), and answers as its service does, with status for its failures."""

import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Server:
    def __init__(self, lists=None, *, status=200, error=None, body=None):
        self.lists, self.status, self.error, self.body = dict(lists or {}), status, error, body
        self.seen: list[tuple[str, str, str]] = []
        s = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                s.seen.append((self.command, self.path, self.headers.get("Authorization") or ""))
                status, out = s.answer(urllib.parse.urlsplit(self.path))
                raw = out if isinstance(out, bytes) else json.dumps(out).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_POST = do_DELETE = do_GET

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def answer(self, url) -> tuple[int, object]:
        raise NotImplementedError

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Stripe(Server):
    """Stripe Issuing's lists (/v1/issuing/authorizations, disputes, cards), as Stripe answers them, up to limit."""

    def answer(self, url):
        if self.status != 200:
            return self.status, {"error": {"type": "invalid_request_error", "message": self.error or "refused"}}
        kind = url.path.rsplit("/", 1)[1]
        limit = int(urllib.parse.parse_qs(url.query).get("limit", ["100"])[0])
        data = self.lists.get(kind, [])[:limit]
        return 200, {"object": "list", "url": url.path, "has_more": False, "data": data}


class Lithic(Server):
    """Lithic's lists (/v1/transactions, disputes, cards), as Lithic answers them."""

    def answer(self, url):
        if self.status != 200:
            return self.status, {"message": self.error or "refused"}
        return 200, {"data": self.lists.get(url.path.rsplit("/", 1)[1], []), "has_more": False}


class Business(Server):
    """A UCP business: its profile at /.well-known/ucp is body (bytes for a reply that isn't JSON)."""

    def answer(self, url):
        if url.path != "/.well-known/ucp":
            return 404, {}
        return self.status, self.body
