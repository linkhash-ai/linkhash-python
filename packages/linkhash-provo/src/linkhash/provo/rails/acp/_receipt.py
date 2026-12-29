"""Write one signed receipt from what the `payment()` block recorded of an ACP checkout."""

from __future__ import annotations

from typing import TYPE_CHECKING

from linkhash.core.signing import RecordSigner

from ..._internal._checkout import _unknown, agreed, unsent
from ..._internal.block._receipts import block_receipt, fiat
from ..._internal.block._refusing import refused_outcome
from ...spec.outcome import ErrorCode, FinalityClass, Outcome, Stage, Status
from ...spec.receipt import Receipt, allowed_detail
from .._logged import logged
from ._common import DEBUG_DETAIL_KEYS, RAIL, RAIL_DETAIL_KEYS, _to
from ._outcome import _offer, session_outcome

if TYPE_CHECKING:
    from ..._internal.block._block_state import BlockState


class _Receipts:
    """The part of the ACP attachment that writes a block's receipt from what it recorded."""

    signer: RecordSigner  # the attachment's key

    @staticmethod
    def _forget_answer(state: BlockState) -> None:
        state.acp.reply = None

    @staticmethod
    def _forget_checkout(state: BlockState) -> None:
        state.acp.reply = state.acp.session = None  # its id and URL are kept apart

    forgets = (_forget_answer, _forget_checkout)

    def finish_block(self, state: BlockState, error: BaseException | None) -> Receipt | None:
        """Write the block's receipt.

        Args:
            state: The block's recorded state.
            error: What the block raised, if anything.
        """
        session = state.acp.session or {}
        reply = state.acp.reply
        detail = {"rail": RAIL, **(state.acp.allowance or {})}
        detail.update(
            sessionId=state.acp.session_id or session.get("id"),
            sessionUrl=state.acp.session_url,
            idempotencyKey=state.acp.idempotency_key,
        )
        offer = _offer(session, detail)
        outcome = self._outcome(state, reply, session, agreed(state, offer), detail, error)
        kept, debug = allowed_detail(detail, RAIL_DETAIL_KEYS, DEBUG_DETAIL_KEYS)
        allowance = state.acp.allowance or {}
        max_money = None
        if allowance.get("allowanceMaxMinor") is not None and allowance.get("allowanceCurrency"):
            max_money = fiat(allowance["allowanceMaxMinor"], allowance["allowanceCurrency"])
        elif state.sent and offer is not None:
            max_money = offer["amount"]
        return logged(
            block_receipt(
                state,
                self.signer,
                rail=RAIL,
                outcome=outcome,
                to=_to(state, allowance),
                max_money=max_money,
                offer=offer,
                rail_detail=kept,
            ),
            debug,
        )

    def _outcome(
        self,
        state: BlockState,
        reply: dict | None,
        session: dict,
        offer: dict | None,
        detail: dict,
        error: BaseException | None,
    ) -> Outcome:
        if denied := refused_outcome(state):  # a policy said no (or a mandate, with none): nothing was sent
            return denied
        if state.acp.call == "cancel":
            why = "the cancel call failed"
            if reply is not None and 200 <= reply["status"] < 300:
                if reply["body"].get("status") == "canceled":
                    return Outcome(status=Status.CANCELLED, stage=Stage.VALIDATE, finality_class=FinalityClass.NONE)
                why = "the merchant didn't confirm the cancel"
            return Outcome.failed(ErrorCode.VALIDATION_FAILED, Stage.VALIDATE, message=why)
        if reply is None:
            if unsent(error, state.acp.request):  # no connection was made: nothing reached the merchant
                why = f"complete wasn't sent: the merchant couldn't be reached ({type(error).__name__})"
                return Outcome.failed(ErrorCode.RAIL_UNAVAILABLE, Stage.VALIDATE, message=why)
            code = ErrorCode.TIMEOUT if error is not None and "Timeout" in type(error).__name__ else None
            name = type(error).__name__ if error else "none"
            why = f"no reply to complete, which may have reached the merchant ({name})"
            return _unknown(code or ErrorCode.RAIL_UNAVAILABLE, why)
        detail["httpStatus"] = reply["status"]
        detail["idempotentReplay"] = reply["replayed"] or None
        if 200 <= reply["status"] < 300:
            if not (reply["body"].get("id") and "status" in reply["body"]):  # accepted, but how can't be read
                return _unknown(ErrorCode.RAIL_UNAVAILABLE, f"complete answered {reply['status']}, not with a session")
            return session_outcome(reply["body"], offer, detail)
        err = reply["body"]
        detail.update(errorType=err.get("type"), errorCode=err.get("code"), errorMessage=err.get("message"))
        if reply["status"] == 409:  # idempotency_in_flight: the original complete is still running
            return _unknown(ErrorCode.TIMEOUT, "the merchant is still processing this complete")
        if reply["status"] >= 500 or err.get("type") in ("processing_error", "service_unavailable"):
            return _unknown(ErrorCode.RAIL_UNAVAILABLE, f"the merchant failed after complete ({reply['status']})")
        return Outcome.failed(ErrorCode.VALIDATION_FAILED, Stage.VALIDATE, message=err.get("message") or None)
