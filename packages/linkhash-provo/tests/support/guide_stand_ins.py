"""Local stand-ins for the guide's ACP, UCP and card examples, over real HTTP: one server that answers as an ACP
merchant (/acp/...) and its payment provider (/psp/agentic_commerce/delegate_payment), a UCP business (/ucp/..., its
profile at /.well-known/ucp, signing its checkouts for UCP's AP2 extension) and its tokenizer
(/tokenizer/ucp/tokenize), Stripe's Issuing API with its test helpers (/v1/...) and its shared payment tokens, a
remote receipt signer (/signer/...) and the user's AP2 credential provider (/cp/token), so the examples run as
written, from their own files.

Each part loads only what it needs, so a test on one rail's install starts only that rail's parts: the ACP merchant
and the UCP business need httpx (UCP's also the MCP SDK for ucp_mcp_server), Stripe's Issuing API stripe-python, the
credential provider AP2's SDK. The parts' own classes are in support.guide_acp, support.guide_ucp and
support.guide_issuing; UcpShop, AP2_PROFILES, STRIPE_HANDLER and ucp_mcp_server() are read from here too."""

import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING

from support.servers import Served

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from support.guide_acp import Shop
    from support.guide_issuing import Issuing
    from support.guide_ucp import UcpShop
    from support.ucp_ap2 import CredentialProvider

PARTS = ("acp", "ucp", "issuing", "tokens", "signer", "cp")  # every part: what a test gets unless it names its own
LITHIC_CARD = "0f6c1d2e-3a4b-4c5d-8e9f-a0b1c2d3e4f5"  # the guide's Lithic example pays with it

_FROM_UCP = ("UcpShop", "AP2_PROFILES", "STRIPE_HANDLER", "ucp_mcp_server")


def __getattr__(name):
    """The UCP business's names, read from support.guide_ucp only when asked for (it needs httpx)."""
    if name in _FROM_UCP:
        import support.guide_ucp

        return getattr(support.guide_ucp, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class RailsStub(Served):
    """parts: the stand-ins it serves (PARTS: all of them); a request to one it doesn't serve is answered 404.
    seen: each request it was sent, (method, path, headers, body), for tests that check what a client sent.
    keep_alive: it keeps each connection open for the client's next request (HTTP/1.1), as a real business does,
    until the client closes it; else it closes each after its reply (HTTP/1.0)."""

    def __init__(self, total=1, keep_alive=False, parts=PARTS):
        unknown = set(parts) - set(PARTS)
        if unknown:
            raise ValueError(f"no such part: {sorted(unknown)}")
        self.parts = set(parts)
        self._shop: Shop | None = None
        self._business: UcpShop | None = None
        self._issuing: Issuing | None = None
        self._credential_provider: CredentialProvider | None = None
        self._signing_key: Ed25519PrivateKey | None = None
        public = b""
        if "acp" in self.parts:
            import support.guide_acp

            self._shop = support.guide_acp.Shop(total)
        if "ucp" in self.parts:
            import support.guide_ucp

            self._business = support.guide_ucp.UcpShop(total)
        if "issuing" in self.parts:
            import support.guide_issuing

            self._issuing = support.guide_issuing.Issuing()
        if "cp" in self.parts:
            import support.ucp_ap2

            # the user's (/cp/token): the test sets its bank
            self._credential_provider = support.ucp_ap2.CredentialProvider(bank=None)
        if "signer" in self.parts:
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric import ed25519

            # a remote receipt signer's key (/signer): never sent
            self._signing_key = ed25519.Ed25519PrivateKey.generate()
            public = self._signing_key.public_key().public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
            )
        self.seen = []
        self.issued = []  # each shared payment token Stripe's API was asked for: the request's fields
        s = self

        def missing(part):
            return json.dumps({"error": f"this stand-in serves no {part} part"}).encode(), 404, "application/json"

        def through(handler, command, url, headers, body):
            """A request to the ACP merchant or the UCP business, which answer httpx's requests."""
            import httpx

            r = handler(httpx.Request(command, url, headers=headers, content=body))
            return r.content, r.status_code, "application/json"

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1" if keep_alive else "HTTP/1.0"

            def log_message(self, format, *args):
                pass

            def _any(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                url = f"http://127.0.0.1{self.path}"
                s.seen.append((self.command, self.path, dict(self.headers), body))
                if self.path == "/cp/token" and self.command == "POST":  # the user's AP2 credential provider
                    if s._credential_provider is None:
                        out, status, ctype = missing("cp")
                    else:
                        asked = json.loads(body or b"{}")
                        try:
                            credential = s._credential_provider(
                                {"id": asked.get("checkout_id")}, asked["payment_mandate"]
                            )
                            out, status = json.dumps(credential).encode(), 200
                        except Exception as e:  # it refused the payment mandate
                            out, status = json.dumps({"error": type(e).__name__}).encode(), 403
                        ctype = "application/json"
                elif self.path.startswith("/signer/") and s._signing_key is None:
                    out, status, ctype = missing("signer")
                elif self.path == "/signer/public-key":
                    out, status, ctype = public, 200, "application/x-pem-file"
                elif self.path == "/signer/sign" and self.command == "POST" and s._signing_key is not None:
                    out, status, ctype = s._signing_key.sign(body), 200, "application/octet-stream"
                elif self.path == "/v1/shared_payment/issued_tokens" and self.command == "POST":  # Stripe's tokens
                    if "tokens" not in s.parts:
                        out, status, ctype = missing("tokens")
                    else:
                        s.issued.append({k: v[0] for k, v in urllib.parse.parse_qs(body.decode()).items()})
                        token = {"id": f"spt_stub_{len(s.issued)}", "object": "shared_payment.issued_token"}
                        out = json.dumps({**token, "status": "active"}).encode()
                        status, ctype = 200, "application/json"
                elif self.path.startswith("/v1/"):
                    if s._issuing is None:
                        out, status, ctype = missing("issuing")
                    else:
                        text, status, _ = s._issuing.request(
                            self.command.lower(), url, dict(self.headers), body.decode()
                        )
                        out, ctype = text.encode(), "application/json"
                elif self.path == "/.well-known/ucp" or self.path.startswith(("/ucp/", "/tokenizer/")):
                    if s._business is None:
                        out, status, ctype = missing("ucp")
                    elif self.path == "/.well-known/ucp":
                        out, status, ctype = json.dumps(s._business.profile()).encode(), 200, "application/json"
                    else:
                        out, status, ctype = through(s._business, self.command, url, dict(self.headers), body)
                elif s._shop is None:
                    out, status, ctype = missing("acp")
                else:
                    out, status, ctype = through(s._shop, self.command, url, dict(self.headers), body)
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Request-Id", "req_stub")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            do_GET = do_POST = _any

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        if self._business is not None:
            self._business.base = self.url  # its profile names its REST endpoint here

    def _part(self, name, value):
        if value is None:
            raise AttributeError(f"this stand-in serves no {name} part (RailsStub(parts=...))")
        return value

    @property
    def shop(self) -> "Shop":
        """The ACP merchant (and its payment provider)."""
        return self._part("acp", self._shop)

    @shop.setter
    def shop(self, value: "Shop") -> None:
        self._shop = value

    @property
    def business(self) -> "UcpShop":
        """The UCP business."""
        return self._part("ucp", self._business)

    @business.setter
    def business(self, value: "UcpShop") -> None:
        self._business = value

    @property
    def issuing(self) -> "Issuing":
        """Stripe's Issuing API."""
        return self._part("issuing", self._issuing)

    @issuing.setter
    def issuing(self, value: "Issuing") -> None:
        self._issuing = value

    @property
    def credential_provider(self) -> "CredentialProvider":
        """The user's AP2 credential provider."""
        return self._part("cp", self._credential_provider)

    @credential_provider.setter
    def credential_provider(self, value: "CredentialProvider") -> None:
        self._credential_provider = value

    @property
    def signing_key(self) -> "Ed25519PrivateKey":
        """The remote receipt signer's key."""
        return self._part("signer", self._signing_key)
