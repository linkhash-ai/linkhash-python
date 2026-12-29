"""An in-memory ACP merchant (httpx.MockTransport) that answers as the 2026-04-17 spec says, in each way a
checkout can end."""

import httpx

BASE = "https://shop.example/acp"


class Merchant:
    """mode: ok | auth | declined | error | processing | lost | inflight | bad"""

    def __init__(self):
        self.mode, self.completes, self.seen_keys, self.state = "ok", 0, [], "ready_for_payment"
        self.total: int | str = 89900  # its sessions' total, in minor units (anything else: a total it can't give)
        self.uncanceled: dict | None = None  # what it answers a cancel with, when it doesn't cancel
        self.currency = "usd"  # what its sessions are priced in
        self.handlers: list[str] | None = None  # the payment handlers its sessions name (capabilities.payment.handlers)

    def session(self, status=None, order=False, messages=()):
        s = {
            "id": "cs_1",
            "status": status or self.state,
            "currency": self.currency,
            "totals": [
                {"type": "subtotal", "display_text": "Subtotal", "amount": self.total},
                {"type": "total", "display_text": "Total", "amount": self.total},
            ],
            "line_items": [],
            "messages": list(messages),
            "links": [{"type": "terms_of_use", "url": "https://shop.example/terms"}],
            "expires_at": "2099-01-01T00:00:00Z",
        }
        if order:
            s["order"] = {"id": "ord_1", "status": "confirmed", "checkout_session_id": "cs_1"}
        if self.handlers is not None:
            s["capabilities"] = {"payment": {"handlers": [handler(psp) for psp in self.handlers]}}
        return s

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/agentic_commerce/delegate_payment"):
            return httpx.Response(201, json={"id": "vt_secret_token", "created": "2026-11-05T00:00:00Z"})
        if path.endswith("/checkout_sessions") and request.method == "POST":
            return httpx.Response(201, json=self.session())
        if path.endswith("/complete"):
            self.completes += 1
            self.seen_keys.append(request.headers.get("Idempotency-Key"))
            if self.mode == "lost":
                raise httpx.ReadTimeout("no reply", request=request)
            if self.mode == "error":
                self.state = "complete_in_progress"
                return httpx.Response(500, json={"type": "processing_error", "code": "x", "message": "boom"})
            if self.mode == "processing":  # its payment processing failed, which it answers with a 4xx
                return httpx.Response(400, json={"type": "processing_error", "code": "x", "message": "boom"})
            if self.mode == "inflight":
                return httpx.Response(
                    409,
                    json={"type": "invalid_request", "code": "idempotency_in_flight", "message": "in flight"},
                    headers={"Retry-After": "2"},
                )
            if self.mode == "bad":
                return httpx.Response(
                    400,
                    json={
                        "type": "invalid_request",
                        "code": "invalid_email",
                        "message": "The email address format is invalid",
                    },
                )
            if self.mode == "auth":
                return httpx.Response(200, json=self.session("authentication_required"))
            if self.mode == "unknown":  # a status ACP's spec doesn't define
                self.state = "order_processing"
                return httpx.Response(200, json=self.session("order_processing"))
            if self.mode == "declined":
                msg = {"type": "error", "code": "payment_declined", "content": "card declined"}
                return httpx.Response(200, json=self.session("ready_for_payment", messages=[msg]))
            self.state = "completed"
            return httpx.Response(200, json=self.session("completed", order=True))
        if path.endswith("/cancel"):
            if self.uncanceled is not None:  # it answers, with the session as it still is
                return httpx.Response(200, json=self.uncanceled)
            return httpx.Response(200, json=self.session("canceled"))
        if request.method == "GET":  # the session, as it is now
            return httpx.Response(200, json=self.session(order=self.state == "completed"))
        return httpx.Response(404, json={"type": "invalid_request", "code": "not_found", "message": "?"})


def handler(psp: str) -> dict:
    """A payment handler as ACP 2026-04-17's checkout names one (PaymentHandler): its fields, for psp."""
    return {
        "id": f"{psp}_card",
        "name": "dev.acp.tokenized.card",
        "version": "2026-04-17",
        "spec": "https://www.agenticcommerce.dev/docs/reference/payments",
        "requires_delegate_payment": True,
        "requires_pci_compliance": False,
        "psp": psp,
        "config_schema": "https://www.agenticcommerce.dev/schemas/handler-config.json",
        "instrument_schemas": ["https://www.agenticcommerce.dev/schemas/card.json"],
        "config": {},
    }
