"""What every part of the ACP rail shares: its constants, the `railDetail` keys it may write, and small helpers for
sessions."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING

from ..._internal._checkout import total
from ...spec.outcome import ErrorCode, PendingReason, Stage

if TYPE_CHECKING:
    import httpx

    from ..._internal.block._block_state import BlockState

log = logging.getLogger("linkhash.provo")


RAIL = "acp"
SPEC_VERSION = "2026-04-17"  # the version of ACP's spec Provo reads: a request's API-Version, unless it has one
ATTACHMENT = "_provo_acp"  # attach()'s, on the client it watches


def version_header(http: httpx.Client | httpx.AsyncClient) -> dict:
    """The `API-Version` header ACP requires, for a request through `http`: {} when your client sets its own."""
    return {} if "API-Version" in http.headers else {"API-Version": SPEC_VERSION}


PENDING_WINDOW = timedelta(hours=1)  # when the session says nothing about its expiry


RAIL_DETAIL_KEYS = frozenset(
    {
        "rail",
        "sessionId",
        "sessionUrl",
        "sessionStatus",
        "orderId",
        "orderStatus",
        "currency",
        "totalMinor",
        "httpStatus",
        "errorType",
        "errorCode",
        "messageCode",
        "idempotencyKey",
        "idempotentReplay",
        "allowanceMaxMinor",
        "allowanceCurrency",
        "allowanceMerchantId",
        "allowanceSessionId",
        "allowanceExpiresAt",
        "paymentMethodType",
        "paymentMethodBrand",
        "paymentMethodLast4",
        "resolvesReceiptId",
        "resolvesVia",
    }
)


DEBUG_DETAIL_KEYS = frozenset({"errorMessage", "messageText"})


# A session's status after complete, as an outcome vocabulary pending reason (when there's no order yet).
PENDING = {
    "authentication_required": (PendingReason.PAYER_ACTION, "3ds"),
    "requires_escalation": (PendingReason.PAYER_ACTION, "escalation"),
    "complete_in_progress": (PendingReason.COUNTERPARTY, None),
    "in_progress": (PendingReason.COUNTERPARTY, None),
    # not human_approval, which is your own policy asking before anything was sent: here complete went out
    "pending_approval": (PendingReason.COUNTERPARTY, None),
}


# The session statuses ACP's spec (2026-04-17) defines in which complete placed no order. After complete, a status it
# doesn't define can't say whether one was placed, so it is settlement_unknown, for resolve().
NOT_PLACED = frozenset({"incomplete", "not_ready_for_payment", "ready_for_payment"})

# messages[].code on a session that wasn't completed
MESSAGE_CODES = {
    "payment_declined": (ErrorCode.COUNTERPARTY_REJECTED, Stage.AUTHORIZE),
    "requires_3ds": None,  # pending payer_action, like authentication_required
    "expired": (ErrorCode.CREDENTIAL_EXPIRED, Stage.VALIDATE),
    "out_of_stock": (ErrorCode.COUNTERPARTY_REJECTED, Stage.AUTHORIZE),
    "maximum_exceeded": (ErrorCode.LIMIT_EXCEEDED, Stage.AUTHORIZE),
    "rate_limited": (ErrorCode.RAIL_UNAVAILABLE, Stage.VALIDATE),
}


def _to(state: BlockState, allowance: dict) -> dict:
    to = {"url": state.acp.session_url}
    if allowance.get("allowanceMerchantId"):
        to["merchantId"] = allowance["allowanceMerchantId"]
    return to


_total = total  # one reader for both checkout rails
