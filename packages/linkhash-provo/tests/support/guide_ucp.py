"""The guide's UCP business stand-in: a business with a total set per test that names itself, signs its checkouts
for a platform whose profile lists UCP's AP2 extension, and serves its profile; and ucp_mcp_server(), the same
business over MCP (the MCP SDK's MCPServer). RailsStub serves it over HTTP (support.guide_stand_ins)."""

import base64
import json
import re

import httpx

from support.ucp_business import Business


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


# Platform profiles that list UCP's AP2 extension: the stand-in business knows them rather than fetching them (a real
# one reads the platform's profile). The guide's AP2 examples send this one; every other example, a plain one.
AP2_PROFILES = ("https://agent.example/ap2/.well-known/ucp",)


def _platform(request: httpx.Request) -> str | None:
    """The platform's profile URL its UCP-Agent header names."""
    found = re.search(r'profile="([^"]+)"', request.headers.get("UCP-Agent") or "")
    return found.group(1) if found else None


STRIPE_HANDLER = {  # Stripe's UCP payment handler, as the business's checkouts name it: its Stripe profile
    "id": "stripe_payments",
    "version": "2026-06-25",
    "config": {"environment": "testmode", "business_profile": "profile_fare_shop"},
}


class UcpShop(Business):
    """The UCP business, with a total set per test (minor units), that names itself (merchant: fare-shop). For a
    platform whose profile lists AP2 (AP2_PROFILES), UCP's AP2 extension is on: it signs each checkout
    (ap2.merchant_authorization, ES256), and at complete checks both mandates, as it and its payment processor do,
    against bank's key (the test sets it). base: where it's served, for its profile's REST endpoint (RailsStub sets
    it); mcp: its MCP endpoint, which the profile names too when it's set."""

    KID = "fare-shop-2026"

    def __init__(self, total=1):
        from cryptography.hazmat.primitives.asymmetric import ec

        super().__init__(total)
        self.key, self.bank = ec.generate_private_key(ec.SECP256R1()), None
        self.base: str | None = None  # its REST endpoint's base, once it's served
        self.mcp: str | None = None  # its MCP endpoint, once it's served
        self.refused = []
        self.handlers = {"com.stripe.payments": [STRIPE_HANDLER]}  # its checkouts name Stripe's, with its profile

    def checkout(self, *a, **kw):
        return {**super().checkout(*a, **kw), "merchant": {"id": "fare-shop", "name": "Fare Shop"}}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        ap2 = _platform(request) in AP2_PROFILES
        if ap2 and request.method == "POST" and request.url.path.endswith("/complete"):
            from support.ucp_ap2 import processor_check  # AP2's: only an AP2 platform's checkouts need it

            problem = processor_check(json.loads(request.content or b"{}"), self.bank)
            if problem:
                self.refused.append(problem)
                msg = {"type": "error", "code": "mandate_required", "content": problem, "severity": "recoverable"}
                return httpx.Response(200, json=self._signed(self.checkout("incomplete", messages=[msg])))
        r = super().__call__(request)
        body = r.json() if ap2 and r.headers.get("content-type", "").startswith("application/json") else None
        if isinstance(body, dict) and body.get("id") and "totals" in body:
            return httpx.Response(r.status_code, json=self._signed(body))
        return r

    def _signed(self, c: dict) -> dict:
        """The checkout, signed by the business (UCP's AP2 extension)."""
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
        from linkhash.core import canonicalize

        header = _b64(json.dumps({"alg": "ES256", "kid": self.KID}).encode())
        signed = (
            f"{header}.{_b64(canonicalize({k: v for k, v in c.items() if k != 'ap2'}, allow_floats=True))}".encode()
        )
        r, s = decode_dss_signature(self.key.sign(signed, ec.ECDSA(hashes.SHA256())))
        signature = f"{header}..{_b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
        return {**c, "ap2": {"merchant_authorization": signature}}

    def profile(self) -> dict:
        n = self.key.public_key().public_numbers()
        jwk = {
            "kty": "EC",
            "crv": "P-256",
            "kid": self.KID,
            "x": _b64(n.x.to_bytes(32, "big")),
            "y": _b64(n.y.to_bytes(32, "big")),
        }
        version, schema = "2026-08-25", "https://ucp.dev/2026-08-25/schemas/shopping/checkout.json"
        services = [{"version": version, "transport": "rest", "endpoint": f"{self.base}/ucp"}] if self.base else []
        services += [{"version": version, "transport": "mcp", "endpoint": self.mcp}] if self.mcp else []
        ucp = {  # as UCP's schema has a business's profile
            "version": version,
            "services": {"dev.ucp.shopping": services},
            "capabilities": {"dev.ucp.shopping.checkout": [{"version": version, "schema": schema}]},
            "payment_handlers": {
                "com.stripe.payments": [{"id": "stripe_payments", "version": version}],
                "com.example.wallet": [{"id": "wallet", "version": version}],  # the credential provider's (AP2)
            },
        }
        return {"ucp": ucp, "keys": [jwk]}


def ucp_mcp_server(total=1):
    """Stands in for the business's MCP endpoint: UCP's checkout tools, on the MCP SDK's own server."""
    from mcp.server.mcpserver import MCPServer

    shop, server = UcpShop(total), MCPServer("fare-shop")
    base = "http://127.0.0.1/ucp"

    def call(method, path, meta, checkout=None):
        headers = {"Idempotency-Key": (meta or {}).get("idempotency-key") or ""}
        profile = ((meta or {}).get("ucp-agent") or {}).get("profile")
        if profile:  # the platform's profile, as the call's meta names it (UCP's MCP binding)
            headers["UCP-Agent"] = f'profile="{profile}"'
        return shop(httpx.Request(method, base + path, headers=headers, json=checkout or {})).json()

    @server.tool(structured_output=True)
    def create_checkout(meta: dict, checkout: dict) -> dict[str, object]:
        return call("POST", "/checkout-sessions", meta, checkout)

    @server.tool(structured_output=True)
    def get_checkout(meta: dict, id: str) -> dict[str, object]:
        return call("GET", f"/checkout-sessions/{id}", meta)

    @server.tool(structured_output=True)
    def complete_checkout(meta: dict, id: str, checkout: dict) -> dict[str, object]:
        return call("POST", f"/checkout-sessions/{id}/complete", meta, checkout)

    @server.tool(structured_output=True)
    def cancel_checkout(meta: dict, id: str) -> dict[str, object]:
        return call("POST", f"/checkout-sessions/{id}/cancel", meta)

    return server
