"""Stripe's shared payment tokens, the agent's side, offline: a local stand-in for POST
/v1/shared_payment/issued_tokens that records each request's fields and answers as Stripe does: a token, or (mode
"refuse") Stripe's refusal, as its API words it. Its Idempotency-Key works as Stripe's: the same key with the same
fields gets the first answer again, and with other fields Stripe's idempotency_error. Mode "lost": the token is
issued, but the connection drops before the answer. It keeps each connection open for the next request (HTTP/1.1), as
Stripe's API does, so a client left open leaves its connection to the garbage collector, which warns."""

import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from support.servers import Served

SELLER = "profile_test_shop"  # the business's Stripe profile
HANDLER = {
    "id": "stripe_payments",
    "version": "2026-06-25",
    "config": {"environment": "testmode", "business_profile": SELLER},
}


PATH = "/v1/shared_payment/issued_tokens"  # Stripe's issued-tokens API


class StripeTokens(Served):
    """issued: each request, as {fields, version (Stripe-Version), auth (its scheme only), idempotency (its
    Idempotency-Key)}. minted: the tokens it issued (a replayed answer isn't a new one)."""

    def __init__(self):
        self.issued, self.mode, self.minted, self.keys = [], "ok", [], {}
        s = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"  # keep-alive, as Stripe's API

            def log_message(self, format, *args):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                fields = {k: v[0] for k, v in urllib.parse.parse_qs(body).items()}
                auth = (self.headers.get("Authorization") or "").split(" ")[0]
                key = self.headers.get("Idempotency-Key")
                s.issued.append(
                    {"fields": fields, "version": self.headers.get("Stripe-Version"), "auth": auth, "idempotency": key}
                )
                if self.path != PATH:  # Stripe's issued-tokens API, and nothing else
                    out, status = (
                        {"error": {"type": "invalid_request_error", "message": "Unrecognized request URL"}},
                        404,
                    )
                elif key in s.keys and s.keys[key][0] != fields:
                    message = (
                        "Keys for idempotent requests can only be used with the same parameters they were first "
                        "used with."
                    )
                    out, status = {"error": {"type": "idempotency_error", "message": message}}, 400
                elif key in s.keys:
                    out, status = s.keys[key][1], 200  # Stripe's replay of the first answer
                elif s.mode == "refuse":
                    message = "The network_id profile_test_shop is the same as the counterparty network_id."
                    out, status = {"error": {"type": "invalid_request_error", "message": message}}, 400
                else:
                    s.minted.append(f"spt_test_{len(s.minted) + 1}")
                    out = {"id": s.minted[-1], "object": "shared_payment.issued_token", "status": "active"}
                    status = 200
                    if key:
                        s.keys[key] = (fields, out)
                    if s.mode == "lost":  # issued, but the answer never arrives
                        self.close_connection = True
                        return
                raw = json.dumps(out).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"  # Stripe's API base, as base_url takes it
