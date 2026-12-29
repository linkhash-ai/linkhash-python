"""The card issuers' stand-ins over HTTP, for tests that reach them as the SDKs do: through the config's base_url,
not a client handed in. stripe_server() serves a FakeIssuing (stripe-python's own HTTPClient hook) at a URL;
lithic_server() serves a FakeLithic's cards and transactions as Lithic's REST API answers them. Each records the
Authorization header of every request it was sent (seen), so a test can check which key reached it."""

import json
import threading
import urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

from support.servers import Served


class _Server(Served):
    def __init__(self, answer):
        self.seen: list[tuple[str, str, str]] = []  # (method, path, Authorization)
        s = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def _any(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                s.seen.append((self.command, self.path, self.headers.get("Authorization") or ""))
                out, status = answer(self.command, self.path, dict(self.headers), body)
                raw = out.encode() if isinstance(out, str) else out
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = do_PATCH = do_DELETE = _any

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"


def stripe_server(issuing) -> _Server:
    """A FakeIssuing over HTTP: each request is answered as the fake answers stripe-python's HTTPClient."""

    def answer(method, path, headers, body):
        post = body.decode() if body else None  # as stripe-python hands its HTTPClient a form: a string
        out, status, _ = issuing.request(method.lower(), f"https://api.stripe.com{path}", headers, post)
        return out, status

    return _Server(answer)


def _plain(value):
    """A FakeLithic object as Lithic's JSON has it."""
    if isinstance(value, SimpleNamespace):
        return {k: _plain(v) for k, v in vars(value).items()}
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, datetime):
        return value.isoformat().replace("+00:00", "Z")
    return value


def lithic_server(fake) -> _Server:
    """A FakeLithic's cards, transactions, disputes (v1) and auth rules (v2) over Lithic's REST API, and its
    sandbox's simulations."""

    def answer(method, path, headers, body):
        url = urllib.parse.urlsplit(path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        parts = url.path.strip("/").split("/")[1:]  # after v1
        try:
            if parts == ["transactions"] and method == "GET":
                begin = datetime.fromisoformat(q["begin"].replace("Z", "+00:00")) if q.get("begin") else None
                found = fake.transactions.list(
                    card_token=q["card_token"],
                    begin=begin,
                    page_size=int(q.get("page_size", 50)),
                    starting_after=q.get("starting_after"),
                )
                return json.dumps({"data": _plain(found.data), "has_more": found.has_more}), 200
            if parts[:1] == ["transactions"] and len(parts) == 2:
                return json.dumps(_plain(fake.transactions.retrieve(parts[1]))), 200
            if parts[:1] == ["cards"] and len(parts) == 2 and method == "GET":
                return json.dumps(_plain(fake.cards.retrieve(parts[1]))), 200
            if parts[:1] == ["simulate"] and method == "POST":  # the sandbox's simulations of a merchant
                asked = json.loads(body or b"{}")
                if parts[1:] == ["authorize"]:
                    keep = ("amount", "descriptor", "pan", "mcc", "merchant_acceptor_id", "merchant_acceptor_country")
                    t = fake.transactions.simulate_authorization(**{k: v for k, v in asked.items() if k in keep})
                    return json.dumps({"token": t.token, "debugging_request_id": "x"}), 200
                if parts[1:] == ["clearing"]:
                    fake.transactions.simulate_clearing(token=asked["token"], amount=asked.get("amount"))
                    return json.dumps({"debugging_request_id": "x"}), 200
                if parts[1:] == ["void"]:
                    fake.transactions.simulate_void(
                        token=asked["token"], type=asked.get("type", "AUTHORIZATION_REVERSAL")
                    )
                    return json.dumps({"debugging_request_id": "x"}), 200
            if parts == ["cards"] and method == "POST":  # your agent's own step: a card it issues
                asked = json.loads(body or b"{}")
                key = {"Idempotency-Key": headers["Idempotency-Key"]} if headers.get("Idempotency-Key") else None
                return json.dumps(_plain(fake.cards.create(**asked, extra_headers=key))), 200
            if parts == ["auth_rules"] and method == "POST":  # v2: a new rule, a draft
                return json.dumps(_plain(fake.auth_rules.v2.create(**json.loads(body or b"{}")))), 200
            if parts[:1] == ["auth_rules"] and parts[2:] == ["promote"] and method == "POST":
                return json.dumps(_plain(fake.auth_rules.v2.promote(parts[1]))), 200
            if parts == ["auth_rules"] and method == "GET":  # v2: the rules bound to a card
                found = fake.auth_rules.v2.list(card_token=q.get("card_token"))
                return json.dumps({"data": _plain(found.data), "has_more": False}), 200
            if parts[:1] == ["auth_rules"] and len(parts) == 2 and method == "GET":  # v2: one rule, by its token
                return json.dumps(_plain(fake.auth_rules.v2.retrieve(parts[1]))), 200
            if parts == ["disputes"]:
                tokens = q.get("transaction_tokens", "").split(",") if q.get("transaction_tokens") else []
                found = fake.disputes.list(transaction_tokens=tokens)
                return json.dumps({"data": _plain(getattr(found, "data", found)), "has_more": False}), 200
        except Exception as e:  # what FakeLithic raises for an unknown token: Lithic's 404
            if type(e).__name__ == "NotFoundError":
                return json.dumps({"message": "not found"}), 404
            raise
        return json.dumps({"message": f"not stood in: {method} {path}"}), 501

    return _Server(answer)
