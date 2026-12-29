"""An in-memory UCP business (httpx.MockTransport) that answers as UCP's checkout REST binding (2026-08-25)
says, in each way a checkout can end, plus a tokenizer that binds a token to the checkout with a usage
limit (as Stripe's com.stripe.payments handler does)."""

import json
from http.server import ThreadingHTTPServer

import httpx

BASE = "https://shop.example/ucp"


UCP_AGENT = {"UCP-Agent": 'profile="https://agent.example/.well-known/ucp"'}


class Business:
    """mode: ok | async | escalate | 3ds | declined | gone | error | busy | lost | conflict | bad. keeps_payment: keep
    the payment a create names and return it in every checkout, without credentials, as UCP's sample business does
    (UCP's checkout carries payment.instruments); else its checkouts carry none."""

    def __init__(self, total: int | str = 89900, *, keeps_payment=False):
        self.mode, self.completes, self.seen_keys, self.state, self.total = "ok", 0, [], "ready_for_complete", total
        self.keeps_payment, self.payment = keeps_payment, None
        self.seen_payments = []
        self.currency = "USD"  # what its checkouts are priced in
        self.adjustments = []  # the order's post-order events (refunds, returns, disputes), as Get Order shows them
        self.handlers = {}  # the payment handlers its checkouts name (ucp.payment_handlers): Stripe's, say

    def checkout(self, status=None, order=False, messages=(), **extra):
        c = {
            "ucp": {"version": "2026-08-25", "status": "success", "payment_handlers": dict(self.handlers)},
            "id": "chk_1",
            "status": status or self.state,
            "currency": self.currency,
            "line_items": [],
            "totals": [{"type": "subtotal", "amount": self.total}, {"type": "total", "amount": self.total}],
            "messages": list(messages),
            "links": [{"type": "terms_of_service", "url": "https://shop.example/terms"}],
            "continue_url": "https://shop.example/checkout/chk_1",
            "expires_at": "2099-01-01T00:00:00Z",
            **extra,
        }
        if self.payment:
            c["payment"] = self.payment
        if order:
            c["order"] = {"id": "ord_1", "permalink_url": "https://shop.example/orders/ord_1"}
            c.pop("continue_url")
        return c

    def order(self, order_id: str) -> dict:
        """Get Order's answer, as UCP's schema has an order: the checkout's, with its adjustments, each with when it
        occurred."""
        return {
            "ucp": {"version": "2026-08-25", "status": "success"},
            "id": order_id,
            "checkout_id": "chk_1",
            "permalink_url": f"https://shop.example/orders/{order_id}",
            "line_items": [],
            "fulfillment": {},
            "currency": "USD",
            "totals": [{"type": "subtotal", "amount": self.total}, {"type": "total", "amount": self.total}],
            "adjustments": [{"occurred_at": "2026-11-14T12:00:00Z", **a} for a in self.adjustments],
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if "/orders/" in path and request.method == "GET":
            return httpx.Response(200, json=self.order(path.rsplit("/", 1)[1]))
        if path.endswith("/tokenize"):
            return httpx.Response(200, json={"type": "stripe_payment_token", "token": "spt_secret"})
        if path.endswith("/checkout-sessions") and request.method == "POST":
            self.state = "ready_for_complete"
            if self.keeps_payment:
                named = (json.loads(request.content or b"{}").get("payment") or {}).get("instruments") or []
                kept = [{k: v for k, v in i.items() if k != "credential"} for i in named if isinstance(i, dict)]
                self.payment = {"instruments": kept} if kept else None
            return httpx.Response(201, json=self.checkout())
        if path.endswith("/complete"):
            self.completes += 1
            self.seen_keys.append(request.headers.get("Idempotency-Key"))
            self.seen_payments.append(json.loads(request.content)["payment"])
            if self.mode == "lost":
                raise httpx.ReadTimeout("no reply", request=request)
            if self.mode == "error":
                self.state = "complete_in_progress"
                return httpx.Response(503, json={"code": "unavailable", "content": "try later"})
            if self.mode == "busy":  # too many requests: it doesn't say whether this one ran
                self.state = "complete_in_progress"
                return httpx.Response(429, json={"code": "rate_limited", "content": "slow down"})
            if self.mode == "conflict":
                return httpx.Response(409, json={"code": "idempotency_conflict", "content": "key reused"})
            if self.mode == "bad":
                return httpx.Response(401, json={"code": "signature_missing", "content": "sign it"})
            if self.mode == "async":
                self.state = "complete_in_progress"
                return httpx.Response(200, json=self.checkout())
            if self.mode == "unknown":  # a status UCP's spec doesn't define
                self.state = "order_processing"
                return httpx.Response(200, json=self.checkout())
            if self.mode == "escalate":
                msg = {
                    "type": "error",
                    "code": "high_value_order",
                    "severity": "requires_buyer_review",
                    "content": "Review this order at the shop",
                }
                return httpx.Response(200, json=self.checkout("requires_escalation", messages=[msg]))
            if self.mode == "3ds":
                action = {"id": "3ds-1", "config": {"url": "https://pay.example/3ds/1"}}
                actions = {"dev.ucp.common.payment.three_ds_challenge": [action]}
                return httpx.Response(200, json=self.checkout("complete_in_progress", actions=actions))
            if self.mode == "declined":
                msg = {"type": "error", "code": "payment_failed", "severity": "recoverable", "content": "declined"}
                return httpx.Response(200, json=self.checkout("incomplete", messages=[msg]))
            if self.mode == "gone":
                msg = {"type": "error", "code": "item_unavailable", "severity": "unrecoverable", "content": "Sold out"}
                return httpx.Response(
                    200, json={"ucp": {"version": "2026-08-25", "status": "error"}, "messages": [msg]}
                )
            self.state = "completed"
            return httpx.Response(200, json=self.checkout("completed", order=True))
        if path.endswith("/cancel"):
            self.state = "canceled"
            return httpx.Response(200, json=self.checkout("canceled"))
        if request.method == "GET":  # Get Checkout: as it is now
            return httpx.Response(200, json=self.checkout(order=self.state == "completed"))
        return httpx.Response(404, json={"code": "not_found", "content": "?"})


def instrument(handler="stripe_payments"):
    return {
        "instruments": [
            {
                "id": "instr_1",
                "handler_id": handler,
                "type": "card",
                "selected": True,
                "display": {"brand": "visa", "last_digits": "4242"},
                "credential": {"type": "stripe_payment_token", "token": "spt_secret"},
            }
        ]
    }


def business_server(b: Business):
    """UCP's checkout tools over MCP (the official SDK's MCPServer), each answered by the in-memory business."""
    from mcp.server.mcpserver import MCPServer

    server = MCPServer("travel-shop")

    def call(method, path, meta, checkout=None):
        headers = {"Idempotency-Key": (meta or {}).get("idempotency-key") or ""}
        return b(httpx.Request(method, BASE + path, headers=headers, json=checkout or {})).json()

    @server.tool(structured_output=True)
    def create_checkout(meta: dict, checkout: dict) -> dict[str, object]:
        return call("POST", "/checkout-sessions", meta, checkout)

    @server.tool(structured_output=True)
    def get_checkout(meta: dict, id: str) -> dict[str, object]:
        return call("GET", f"/checkout-sessions/{id}", meta)

    @server.tool(structured_output=True)
    def complete_checkout(meta: dict, id: str, checkout: dict) -> dict[str, object]:
        return call("POST", f"/checkout-sessions/{id}/complete", meta, checkout)

    return server


def http_server(b: Business) -> tuple[str, ThreadingHTTPServer]:
    """The business over HTTP on this machine, for integration tests: (its base URL, the server, to shut down)."""
    from support.served import served

    return served(b, BASE)
