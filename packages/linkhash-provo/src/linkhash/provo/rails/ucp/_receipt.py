"""Write a UCP `payment()` block's signed receipt from what the attachment recorded."""

from __future__ import annotations

from typing import TYPE_CHECKING

from linkhash.core.signing import RecordSigner

from ..._internal._checkout import _unknown, agreed, unsent
from ..._internal.block._receipts import block_receipt, fiat
from ..._internal.block._refusing import refused_outcome
from ...spec.outcome import ErrorCode, FinalityClass, Outcome, Stage, Status
from ...spec.receipt import Receipt, allowed_detail
from .._logged import logged
from ._common import DEBUG_DETAIL_KEYS, RAIL, RAIL_DETAIL_KEYS
from ._outcome import _message, _offer, checkout_outcome

if TYPE_CHECKING:
    from ..._internal.block._block_state import BlockState


class _Receipts:
    """Writes a block's receipt from what the attachment recorded. Mixed into the attachment."""

    signer: RecordSigner  # the attachment's: its key, its transport (rest or mcp), the finality you gave
    transport: str
    finality: dict

    @staticmethod
    def _forget_answer(state: BlockState) -> None:
        state.ucp.reply = None

    @staticmethod
    def _forget_checkout(state: BlockState) -> None:
        state.ucp.reply = state.ucp.session = None  # its id and URL are kept apart

    forgets = (_forget_answer, _forget_checkout)

    def finish_block(self, state: BlockState, error: BaseException | None) -> Receipt | None:
        checkout = state.ucp.session or {}
        reply = state.ucp.reply
        token = state.ucp.token or {}
        auth = state.ucp.authorization or {}
        transport = state.ucp.transport or self.transport  # the checkout's, whichever client writes this
        detail = {"rail": RAIL, "transport": transport, **token, **(state.ucp.instrument or {})}
        detail.update(state.ucp.signature or {})
        detail.update(
            sessionId=state.ucp.session_id or checkout.get("id"),
            sessionUrl=state.ucp.session_url,
            idempotencyKey=state.ucp.idempotency_key,
            ucpVersion=(checkout.get("ucp") or {}).get("version"),
            merchantAuthorizationKid=auth.get("kid"),
            merchantAuthorizationVerified=auth.get("verified"),
            checkoutHash=auth.get("hash"),
            checkoutMandateRef=state.ucp.checkout_mandate,
            mcpErrorCode=state.ucp.mcp_code,
        )
        offer = _offer(checkout, detail)
        outcome = self._outcome(state, reply, agreed(state, offer), detail, error)
        # whom: the business, by the origin it answers at (its session's URL over REST; over MCP, the business
        # the session was attached for; else its order's, which a completed checkout links to)
        business = _origin(state.ucp.session_url) or state.ucp.business or _origin(detail.get("orderUrl"))
        detail["business"] = business
        if offer is not None and business:
            offer["payTo"] = business
        kept, debug = allowed_detail(detail, RAIL_DETAIL_KEYS, DEBUG_DETAIL_KEYS)
        max_money = None
        if token.get("tokenMaxMinor") is not None and token.get("tokenCurrency"):
            max_money = fiat(token["tokenMaxMinor"], token["tokenCurrency"])
        elif (state.sent or state.authorized is not None) and offer is not None:
            max_money = offer["amount"]
        to = _to(state.ucp.session_url, state.ucp.business, detail["sessionId"])
        return logged(
            block_receipt(
                state,
                self.signer,
                rail=RAIL,
                outcome=outcome,
                to=to,
                max_money=max_money,
                offer=offer,
                rail_detail=kept,
            ),
            debug,
        )

    def _outcome(
        self, state: BlockState, reply: dict | None, offer: dict | None, detail: dict, error: BaseException | None
    ) -> Outcome:
        if denied := refused_outcome(state):  # a policy or the user's mandate said no: nothing was sent
            return denied
        if state.ucp.refused:  # the business's signature didn't hold: nothing was sent
            return Outcome.failed(ErrorCode.VALIDATION_FAILED, Stage.VALIDATE, message=state.ucp.refused)
        if state.ucp.call == "cancel":
            if reply is not None and 200 <= reply["status"] < 300 and reply["body"].get("status") == "canceled":
                return Outcome(status=Status.CANCELLED, stage=Stage.VALIDATE, finality_class=FinalityClass.NONE)
            return Outcome.failed(ErrorCode.VALIDATION_FAILED, Stage.VALIDATE, message="the cancel call failed")
        if state.ucp.call is None:  # mandates() reserved the payment, then nothing was sent
            return Outcome.failed(ErrorCode.VALIDATION_FAILED, Stage.VALIDATE, message="complete wasn't sent")
        if reply is None:
            if unsent(error, state.ucp.request):  # no connection was made: nothing reached the business
                why = f"complete wasn't sent: the business couldn't be reached ({type(error).__name__})"
                return Outcome.failed(ErrorCode.RAIL_UNAVAILABLE, Stage.VALIDATE, message=why)
            code = ErrorCode.TIMEOUT if error is not None and "Timeout" in type(error).__name__ else None
            if state.ucp.mcp_code == -32001:  # MCP's request timeout
                code = ErrorCode.TIMEOUT
            name = type(error).__name__ if error else "none"
            why = f"no reply to complete, which may have reached the business ({name})"
            return _unknown(code or ErrorCode.RAIL_UNAVAILABLE, why)
        if self.transport == "rest":
            detail["httpStatus"] = reply["status"]
        body = reply["body"]
        if 200 <= reply["status"] < 300:
            final = self.finality.get(detail.get("handlerId"), FinalityClass.REVERSIBLE_WINDOW)
            return checkout_outcome(body, offer, detail, final)
        _message(body, detail)
        if reply["status"] >= 500 or reply["status"] == 429:
            return _unknown(ErrorCode.RAIL_UNAVAILABLE, f"the business failed after complete ({reply['status']})")
        # 400, 401, 403, 409 (the key reused with another payload): this request wasn't processed
        return Outcome.failed(
            ErrorCode.VALIDATION_FAILED, Stage.VALIDATE, message=f"complete was refused ({reply['status']})"
        )


def decided_terms(state: BlockState, where: str | None, sid: str | None) -> tuple[dict, dict | None]:
    """Return `(intent.to, offer)` for a payment decided now, as its receipt will name them.

    `intent.to` is the checkout's URL (where complete goes, else where the checkout was seen), else its id. The
    offer is its total, payable to the business at that URL's origin."""
    url = where or state.ucp.session_url
    checkout = state.ucp.session or {}
    to = _to(url, state.ucp.business, state.ucp.session_id or sid or checkout.get("id"))
    offer = _offer(checkout, {}) if checkout else None
    business = _origin(url) or state.ucp.business
    if offer is not None and business:
        offer["payTo"] = business
    if offer is not None and state.stripe_profile:  # the Stripe profile a vault issues the token to
        offer["stripeProfile"] = state.stripe_profile
    return to, offer


def _to(url: str | None, business: str | None, session_id: str | None) -> dict:
    """Return `intent.to`: the checkout's URL over REST; over MCP, the business and the session; else the session."""
    if url:
        return {"url": url}
    if business:
        return {"url": business, "sessionId": session_id}
    return {"sessionId": session_id}


def _origin(url: object) -> str | None:
    """Return a URL's `scheme://host[:port]`: where a UCP business answers and publishes its profile."""
    from urllib.parse import urlsplit

    if not url:
        return None
    u = urlsplit(str(url))
    return f"{u.scheme}://{u.netloc}" if u.scheme and u.netloc else None
