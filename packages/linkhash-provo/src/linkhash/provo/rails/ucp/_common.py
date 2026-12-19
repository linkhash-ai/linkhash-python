"""Shared by the UCP rail's modules: its constants, the `railDetail` keys it writes, its errors, and small helpers."""

from __future__ import annotations

import base64
import hashlib
import logging
from datetime import timedelta
from typing import TypeGuard

from linkhash.core.errors import LinkHashError

from ..._adapters._checkout import total
from ...spec.outcome import ErrorCode, Stage

log = logging.getLogger("linkhash.provo")


RAIL = "ucp"
ATTACHMENT = "_provo_ucp"  # attach()'s or attach_mcp()'s, on the client or session it watches


SESSIONS = "checkout-sessions"


PENDING_WINDOW = timedelta(hours=1)  # when the checkout says nothing about its expiry


THREE_DS = "dev.ucp.common.payment.three_ds_challenge"


CHECKOUT_BINDING = "dev.ucp.shopping.checkout"


MCP_TOOLS = {
    "create_checkout": "session",
    "get_checkout": "session",
    "update_checkout": "session",
    "complete_checkout": "complete",
    "cancel_checkout": "cancel",
}


MCP_NOT_PROCESSED = {-32600, -32601, -32602, -32700}  # JSON-RPC: the request itself was refused


RAIL_DETAIL_KEYS = frozenset(
    {
        "rail",
        "transport",
        "sessionId",
        "sessionUrl",
        "sessionStatus",
        "ucpVersion",
        "orderId",
        "orderUrl",
        "currency",
        "totalMinor",
        "httpStatus",
        "mcpErrorCode",
        "ucpStatus",
        "messageCode",
        "messageSeverity",
        "handlerId",
        "instrumentType",
        "credentialType",
        "instrumentBrand",
        "instrumentLast4",
        "business",
        "x402Payer",
        "x402Network",
        "x402Asset",
        "x402PayTo",
        "x402AmountAtomic",
        "x402Nonce",
        "x402ValidBefore",
        "x402TransferMethod",
        "idempotencyKey",
        "tokenMaxMinor",
        "tokenCurrency",
        "tokenBindingType",
        "tokenBindingId",
        "tokenExpiresAt",
        "merchantAuthorizationKid",
        "merchantAuthorizationVerified",
        "checkoutHash",
        "checkoutMandateRef",
        "signatureKeyId",
        "signatureTag",
        "resolvesReceiptId",
        "resolvesVia",
    }
)


DEBUG_DETAIL_KEYS = frozenset({"messageText"})


# The checkout statuses (UCP's SDK declares them all) in which complete placed no order. A reply with a status it
# doesn't declare isn't a checkout by UCP's schema, and can't say whether one was placed: settlement_unknown.
NOT_PLACED = frozenset({"incomplete", "ready_for_complete"})

# messages[].code with type "error", on a checkout complete didn't finish

MESSAGE_CODES = {
    "payment_failed": (ErrorCode.COUNTERPARTY_REJECTED, Stage.AUTHORIZE),
    "out_of_stock": (ErrorCode.COUNTERPARTY_REJECTED, Stage.AUTHORIZE),
    "item_unavailable": (ErrorCode.COUNTERPARTY_REJECTED, Stage.AUTHORIZE),
    "address_undeliverable": (ErrorCode.VALIDATION_FAILED, Stage.VALIDATE),
    "eligibility_invalid": (ErrorCode.VALIDATION_FAILED, Stage.VALIDATE),
}


class MerchantAuthorizationInvalid(LinkHashError, RuntimeError):
    """Raised when the business's signature on a checkout (`ap2.merchant_authorization`) doesn't verify.

    Complete is not sent. The failed receipt is on the `payment()` block."""


class MandateRequired(LinkHashError, RuntimeError):
    """Raised when a signed checkout (UCP's AP2 extension) is paid without the user's mandates closed for it.

    Either no mandate is open, and UCP lets nothing complete such a checkout without one, or `ucp.mandates()`
    hasn't been called yet. The payment token is not asked for and complete is not sent. The receipt (failed,
    validation_failed) is on the `payment()` block."""


def _payee(checkout: dict) -> dict:
    """Return the checkout's merchant as the payee a mandate is checked against; empty when it names none."""
    merchant = checkout.get("merchant")
    if not isinstance(merchant, dict) or not merchant.get("id"):
        return {}
    return {"payee_id": str(merchant["id"]), "payee_name": str(merchant.get("name") or merchant["id"])}


def _is_checkout(body: object) -> TypeGuard[dict]:
    """Whether body is a checkout, as UCP's SDK reads one (its Checkout model)."""
    from ._models import checkout

    return checkout(body)[0] is not None


_total = total  # the same total reader as ACP's


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64url(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sha256_b64url(text: str) -> str:
    return _b64url(hashlib.sha256(text.encode()).digest())
