"""What every part of the ACP rail shares: its constants, the `railDetail` keys it may write, and small helpers for
sessions."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING

from ..._adapters._checkout import total
from ...spec.outcome import ErrorCode, PendingReason, Stage

if TYPE_CHECKING:
    from ..._adapters.block._block_state import BlockState

log = logging.getLogger("linkhash.provo")


RAIL = "acp"
ATTACHMENT = "_provo_acp"  # attach()'s, on the client it watches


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
    "pending_approval": (PendingReason.HUMAN_APPROVAL, None),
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
