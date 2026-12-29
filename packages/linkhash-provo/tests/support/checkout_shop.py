"""A checkout shop with several sessions at once, for offline tests (httpx.MockTransport):
ACP (checkout_sessions) or UCP (checkout-sessions), each session with its own total and
merchant, and, for UCP, the business's signature on each checkout (ES256), which a test
can strip or spoil. complete answers: 200 completed | a status code | "lost" (no reply) |
"unreachable" (no connection: it never arrives) | "approval" (ACP: a person must approve the order) |
"html", "empty" or "not-a-checkout" (the order is placed, but the 200's body isn't a checkout) |
"no-currency" (completed, the reply has no currency).
A completed session says so when fetched again."""

import base64
import json

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from linkhash.core import canonicalize

from linkhash.provo import NO_POLICY

BASE = "https://shop.example"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class BusinessKey:
    """The business's signing key, and its public JWK (what ucp.attach(business_keys=...) takes)."""

    def __init__(self, kid="shop-2026"):
        self.kid, self.key = kid, ec.generate_private_key(ec.SECP256R1())

    def jwk(self) -> dict:
        n = self.key.public_key().public_numbers()
        x, y = n.x.to_bytes(32, "big"), n.y.to_bytes(32, "big")
        return {"kty": "EC", "crv": "P-256", "kid": self.kid, "x": _b64(x), "y": _b64(y)}

    def sign(self, checkout: dict) -> str:
        """A detached JWS over the checkout (minus ap2), as UCP's AP2 extension signs it."""

        header = _b64(json.dumps({"alg": "ES256", "kid": self.kid}).encode())
        body = {k: v for k, v in checkout.items() if k != "ap2"}
        r, s = decode_dss_signature(
            self.key.sign(f"{header}.{_b64(canonicalize(body, allow_floats=True))}".encode(), ec.ECDSA(hashes.SHA256()))
        )
        return f"{header}..{_b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


class Shop:
    """sessions: {id: {"total": minor units, "merchant": id}}. signature (UCP): "good" (signed
    by key), None (unsigned), or any other value, sent as is (a malformed signature)."""

    def __init__(self, rail: str, sessions: dict, *, key: BusinessKey | None = None, currency: str = "usd"):
        self.rail, self.sessions, self.key, self.currency = rail, sessions, key, currency
        self.path = "checkout_sessions" if rail == "acp" else "checkout-sessions"
        self.completes, self.cancels, self.done = [], [], set()
        self.complete_with: int | str = 200  # what complete answers: a status, or a way it goes wrong
        self.cancel_with: int | str = 200  # what cancel answers: 200 canceled, a status, or "completed" (too late)
        self.reads: str | None = None  # the status its sessions have when fetched; None: ready, or completed once done
        self.signature: dict = {}  # per session: "good" (default with a key), None, or a raw value

    def body(self, sid: str, status: str | None = None, order: bool = False) -> dict:
        s = self.sessions[sid]
        c = {
            "id": sid,
            "status": status or ("ready_for_payment" if self.rail == "acp" else "ready_for_complete"),
            "currency": self.currency if self.rail == "acp" else self.currency.upper(),
            "totals": [{"type": "total", "amount": s["total"]}],
            "line_items": [],
            "messages": [],
        }
        if s.get("merchant"):
            c["merchant"] = {"id": s["merchant"], "name": s["merchant"]}
        if self.rail == "ucp":  # what UCP's schema requires of a checkout too: its subtotal, its links, its handlers
            c["ucp"] = {"version": "2026-08-25", "status": "success", "payment_handlers": {}}
            c["totals"] = [{"type": "subtotal", "amount": s["total"]}, *c["totals"]]
            c["links"] = [{"type": "terms_of_service", "url": f"{BASE}/terms"}]
        if order:
            c["order"] = {"id": f"ord_{sid}", "status": "confirmed", "permalink_url": f"{BASE}/o/{sid}"}
        if self.rail == "ucp" and self.key is not None:
            sig = self.signature.get(sid, "good")
            if sig == "good":
                c["ap2"] = {"merchant_authorization": self.key.sign(c)}
            elif sig is not None:
                c["ap2"] = {"merchant_authorization": sig}
        return c

    def __call__(self, request: httpx.Request) -> httpx.Response:
        parts = [p for p in request.url.path.split("/") if p]
        if parts[-1] == "cancel":
            self.cancels.append(parts[-2])
            if isinstance(self.cancel_with, int) and self.cancel_with != 200:
                return httpx.Response(self.cancel_with, json={"type": "processing_error", "code": "x", "message": "no"})
            if self.cancel_with == "completed":
                return httpx.Response(200, json=self.body(parts[-2], "completed", order=True))
            return httpx.Response(200, json=self.body(parts[-2], "canceled"))
        if parts[-1] == "complete":
            if self.complete_with == "unreachable":
                raise httpx.ConnectError("connection refused", request=request)
            self.completes.append(parts[-2])
            if self.complete_with == "lost":
                self.done.add(parts[-2])
                raise httpx.ReadTimeout("no reply", request=request)
            if self.complete_with == "approval":
                return httpx.Response(200, json=self.body(parts[-2], "pending_approval"))
            if isinstance(self.complete_with, int) and self.complete_with != 200:
                return httpx.Response(
                    self.complete_with, json={"type": "invalid_request", "code": "x", "message": "no"}
                )
            self.done.add(parts[-2])
            unreadable = {
                "html": {"text": "<html>OK</html>"},
                "empty": {"text": ""},
                "not-a-checkout": {"json": {"ok": 1}},
            }
            if self.complete_with in unreadable:
                return httpx.Response(200, **unreadable[self.complete_with])
            body = self.body(parts[-2], "completed", order=True)
            if self.complete_with == "no-currency":
                del body["currency"]
            return httpx.Response(200, json=body)
        sid = parts[-1]
        if self.reads is not None:
            return httpx.Response(200, json=self.body(sid, self.reads))
        return httpx.Response(200, json=self.body(sid, "completed", order=True) if sid in self.done else self.body(sid))

    def client(self, attach, signer, policy=NO_POLICY, **kw) -> httpx.Client:
        """The agent's client for this shop, attached with policy (by default none, said outright)."""
        return attach(signer, httpx.Client(base_url=BASE, transport=httpx.MockTransport(self)), policy=policy, **kw)


COMPLETE = {
    "acp": {"payment_data": {"instrument": {"type": "card"}}},
    "ucp": {"payment": {"instruments": [{"id": "i", "handler_id": "h", "type": "card", "selected": True}]}},
}
