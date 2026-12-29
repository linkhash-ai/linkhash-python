"""From what the payment() block recorded to one signed receipt."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, cast

from linkhash.core.signing import RecordSigner

from ..._internal.block._deciding import decide, local_decision
from ..._internal.block._receipts import block_receipt, money
from ..._internal.block._refusing import refused_outcome
from ...spec._ids import new_decision_id
from ...spec.models import Money
from ...spec.outcome import ErrorCode, FinalityClass, Outcome, PendingReason, Stage, Status
from ...spec.receipt import Receipt, allowed_detail
from .._logged import logged
from . import _escrow
from ._common import DEBUG_DETAIL_KEYS, RAIL, RAIL_DETAIL_KEYS, Tokens, _unknown
from ._outcome import answered, paid, problem_outcome, problem_type, refusal

if TYPE_CHECKING:
    from ..._internal.block._block_state import BlockState
    from ._common import ChallengeLike
    from ._session import _Session

SESSION_WINDOW = timedelta(days=1)  # a voucher is the seller's to settle while its channel is open: ask by then


class _Receipts(Tokens):
    """Writes a block's receipt from what `attach()`'s hooks recorded. Mixed into the attachment."""

    signer: RecordSigner  # the attachment's key

    @staticmethod
    def _forget_answer(state: BlockState) -> None:
        state.paid, state.receipt, state.problem, state.status_code = False, None, None, None
        state.fresh_challenge = None

    forgets = (_forget_answer,)

    def finish_block(self, state: BlockState, error: BaseException | None) -> Receipt | None:
        challenge = state.challenge
        offer = self.offer_of(challenge) if challenge is not None else None
        detail: dict = {"rail": RAIL}  # railDetail: what the challenge and the lookups say
        if challenge is not None:
            r = challenge.request or {}
            details = r.get("methodDetails") or {}
            detail.update(
                method=challenge.method,
                intent=challenge.intent,
                challengeId=challenge.id,
                challengeFormat="x402" if r.get("scheme") == "exact" else "mpp",
                realm=challenge.realm or None,
                currency=r.get("currency") or r.get("asset"),
                recipient=r.get("recipient") or r.get("payTo"),
                chainId=details.get("chainId"),
                networkId=details.get("networkId"),
                amountAtomic=str(r.get("amount")) if r.get("amount") is not None else None,
            )
            if r.get("scheme") == "exact":  # x402's own names, so the x402 lookups can find it
                detail.update(network=r.get("network"), asset=r.get("asset"), payTo=r.get("payTo"))
            elif (state.lookup or {}).get("transferMethod") == "eip3009" and details.get("chainId"):
                detail.update(network=f"eip155:{details['chainId']}", asset=r.get("currency"), payTo=r.get("recipient"))
        detail.update(state.lookup or {})
        outcome = self._outcome(state, error, offer, detail)
        if outcome.status.value == "policy_blocked" and not state.denied:  # pympp's own limits said no
            decide(state, local_decision("deny", [state.refusal_reason], outcome.decision_id))
        kept, debug = allowed_detail(detail, RAIL_DETAIL_KEYS, DEBUG_DETAIL_KEYS)
        receipt = block_receipt(
            state,
            self.signer,
            rail=RAIL,
            outcome=outcome,
            url=state.url,
            max_money=offer["amount"] if offer is not None and state.sent else None,
            offer=offer,
            rail_detail=kept,
        )
        return logged(receipt, debug)

    def _outcome(self, state: BlockState, error: BaseException | None, offer: dict | None, detail: dict) -> Outcome:
        if denied := refused_outcome(state):  # a policy said no (or a mandate, with none), before signing
            detail["refusedBy"] = "provo_policy"
            return denied
        failure = state.failure
        if type(failure).__name__ == "PaymentOutcomeUnknownError":  # money may have moved
            tx = getattr(failure, "transaction_hash", None) or detail.get("txHash")
            if tx:
                detail["txHash"] = tx
            cause = getattr(failure, "cause", None)
            code = ErrorCode.TIMEOUT if "Timeout" in type(cause).__name__ else ErrorCode.RAIL_UNAVAILABLE
            detail["errorMessage"] = str(failure)
            return _unknown(code, Stage.SUBMIT, "sent, but the result couldn't be confirmed", tx)
        if state.aborted is not None:
            return Outcome.failed(ErrorCode.VALIDATION_FAILED, Stage.VALIDATE, message=state.aborted)
        if not state.sent:
            if failure is not None:  # pympp refused before paying
                detail["refusedBy"] = "pympp"
                detail["errorMessage"] = str(failure)
                code, reason = refusal(failure)
                state.refusal_reason = reason
                message = f"refused by pympp before paying: {failure}"[:512]
                if code is ErrorCode.POLICY_DENIED:
                    return Outcome.policy_blocked(decision_id=new_decision_id(), message=message)
                stage = Stage.AUTHORIZE if code is ErrorCode.INSUFFICIENT_FUNDS else Stage.VALIDATE
                return Outcome.failed(code, stage, message=message)
            why = f"no payment was sent ({type(error).__name__ if error else 'unknown'})"
            return Outcome.failed(ErrorCode.VALIDATION_FAILED, Stage.VALIDATE, message=why)
        receipt = state.receipt
        if state.paid:
            if receipt is None or not receipt.get("reference"):
                return _unknown(ErrorCode.RAIL_UNAVAILABLE, Stage.SETTLE, "paid, but no Payment-Receipt came back")
            detail["receiptMethod"] = receipt.get("method")
            if receipt.get("payer"):
                detail.setdefault("payer", receipt["payer"])
            return paid(receipt["reference"], detail.get("method"), cast("dict", offer)["amount"])
        problem = state.problem or {}
        status = state.status_code
        slug = problem_type(problem)
        if slug:
            detail["problemType"] = slug
            detail["problemDetail"] = problem.get("detail")
        if detail.get("mode") == "push" and detail.get("txHash") and status is not None and 400 <= status < 500:
            # Push mode: the credential is the transfer's hash, and the seller refused it. The receipt is failed
            # (credential_invalid) though the money moved (outcome vocabulary, section 10.2, push mode; checked
            # against pympp 0.22.0).
            # - pympp broadcasts a push transfer itself, waits for its receipt, and raises on a reverted one. It hands
            #   the seller the hash only after the transfer succeeded, so the money moved before the seller answered.
            # - The seller refused the proof, so nothing was bought: failed, not settled. railDetail.mode and txHash
            #   say the money moved, so the policies keep their hold as spent. credential_invalid's next step is
            #   fix_configuration: never pay again for it.
            # - A pympp server answers a push with 402 when the challenge expired on the way, or the route or its
            #   secret changed; with 403 when the hash was used already or is bound to another challenge. pympp's
            #   client pays again after neither.
            # - In pull mode the seller broadcasts, so its refusal means nothing moved (below).
            # Recheck this whenever pympp's pin moves: a unit test runs pympp's own push code against a stand-in node.
            answer = f"{status} {slug}" if slug else str(status)
            why = f"refused ({answer}) after the pushed transfer moved: the seller has the money, don't pay again"
            return Outcome.failed(ErrorCode.CREDENTIAL_INVALID, Stage.AUTHORIZE, message=why)
        return answered(status, problem, state.fresh_challenge, state.url)


# ---- MPP sessions -------------------------------------------------------------------------


def session_receipts(owner: _Session, state: BlockState, error: BaseException | None) -> list[Receipt]:
    """Return a session block's receipts, oldest first, each linked after the one before.

    The deposit's receipt comes first when the block made one (escrowed, or what happened to it), then the paid
    request's (pending, since the seller settles the voucher later). A block that paid nothing gets one
    policy_blocked or failed receipt, and a close gets none."""
    s = state.session or {}
    steps = [st for st in s.get("steps") or () if st["action"] != "close"]
    deposit = _last(steps, ("open", "topUp"))
    request = _last(steps, ("open", "voucher"))
    challenge = (request or deposit or {}).get("challenge") or s.get("challenge")
    refused = s.get("refused")
    stopped = bool(state.denied or state.asked)
    asked = s.get("url") is not None or refused is not None or state.aborted is not None or stopped
    if challenge is None or (deposit is None and request is None and not asked):
        return []  # nothing asked to be paid (a close, say)
    if stopped or state.aborted is not None or (deposit is None and request is None):
        return [_unpaid(owner, state, s, challenge, refused or error)]
    made: list[Receipt] = []
    if deposit is not None:
        made.append(_session_receipt(owner, state, s, deposit, "deposit", made))
        if deposit is request and made[-1].to_dict()["outcome"]["status"] == "failed":
            return made  # the seller refused the open itself: no voucher was taken either
    if request is not None:
        made.append(_session_receipt(owner, state, s, request, "request", made))
    return made


def _last(steps: list[dict], actions: tuple[str, ...]) -> dict | None:
    """Return the step a receipt records: the last one sent of these actions that the seller kept, else the last sent.

    pympp signs again after a refusal, and only what the seller kept counts."""
    sent = [st for st in steps if st["action"] in actions]
    kept = [st for st in sent if not (st.get("status") and 400 <= st["status"] < 500 and not st.get("channel_named"))]
    return (kept or sent or [None])[-1]


def _unpaid(
    owner: _Session, state: BlockState, s: dict, challenge: ChallengeLike, cause: BaseException | None
) -> Receipt:
    """Nothing was paid: a policy refused the deposit, Provo or pympp refused before sending, or no step left."""
    detail = _session_detail(challenge, None)
    if denied := refused_outcome(state):
        detail["refusedBy"] = "provo_policy"
        outcome = denied
    elif state.aborted is not None:
        outcome = Outcome.failed(ErrorCode.VALIDATION_FAILED, Stage.VALIDATE, message=state.aborted)
    elif s.get("refused") is not None:
        detail["refusedBy"] = "provo"
        outcome = Outcome.failed(ErrorCode.VALIDATION_FAILED, Stage.VALIDATE, message=f"not sent: {s['refused']}"[:512])
    elif cause is not None:  # pympp refused before signing (its max_deposit, say)
        detail["refusedBy"], detail["errorMessage"] = "pympp", str(cause)
        code, reason = refusal(cause)
        message = f"refused by pympp before paying: {cause}"[:512]
        if code is ErrorCode.POLICY_DENIED:
            outcome = Outcome.policy_blocked(decision_id=new_decision_id(), message=message)
            decide(state, local_decision("deny", [reason], outcome.decision_id))
        else:
            stage = Stage.AUTHORIZE if code is ErrorCode.INSUFFICIENT_FUNDS else Stage.VALIDATE
            outcome = Outcome.failed(code, stage, message=message)
    else:
        outcome = Outcome.failed(ErrorCode.VALIDATION_FAILED, Stage.VALIDATE, message="no payment was sent")
    kept, debug = allowed_detail(detail, RAIL_DETAIL_KEYS, DEBUG_DETAIL_KEYS)
    return logged(
        block_receipt(
            state,
            owner.signer,
            rail=RAIL,
            outcome=outcome,
            url=s.get("url"),
            max_money=None,
            offer=owner.offer_of(challenge),
            rail_detail=kept,
        ),
        debug,
    )


def _session_receipt(
    owner: _Session, state: BlockState, s: dict, step: dict, kind: str, made: list[Receipt]
) -> Receipt:
    """The receipt of one step: kind "deposit" (what it moved into escrow) or "request" (its voucher)."""
    challenge = step["challenge"]
    offer = owner.offer_of(challenge)
    detail = _session_detail(challenge, step)
    if kind == "deposit":
        symbol, decimals = owner.token_of(challenge)
        amount = money(step["deposit"], decimals, symbol)
        offer = {**offer, "amount": amount}
        if state.decided is not None:  # a stale challenge's deposit, retried on a fresh one, was decided on the first
            detail["challengeId"] = state.decided["offer"]["offerRef"]
        detail.update(amountAtomic=str(step["deposit"]), validBefore=step.get("validBefore"))
    else:
        amount = offer["amount"]
        payload = step["payload"]
        detail.update(cumulativeAmount=str(payload.get("cumulativeAmount")), voucherSignature=payload.get("signature"))
        answer = step.get("answer") or {}
        detail.update(acceptedCumulative=answer.get("acceptedCumulative"), spent=answer.get("spent"))
    outcome = _step_outcome(step, kind, amount, detail)
    kept, debug = allowed_detail(detail, RAIL_DETAIL_KEYS, DEBUG_DETAIL_KEYS)
    receipt = block_receipt(
        state,
        owner.signer,
        rail=RAIL,
        outcome=outcome,
        prev_hash=made[-1].receipt_hash if made else None,
        url=s.get("url"),
        max_money=amount,
        offer=offer,
        decided=kind == "deposit",  # what was decided is the deposit; its request spends from it
        rail_detail=kept,
        rail_submitted_at=step.get("submitted_at"),
    )
    return logged(receipt, debug)


def _session_detail(challenge: ChallengeLike, step: dict | None) -> dict:
    """railDetail every receipt of a session carries: the challenge, the channel, the escrow, who pays."""
    r = challenge.request or {}
    details = r.get("methodDetails") or {}
    detail = {
        "rail": RAIL,
        "method": challenge.method,
        "intent": challenge.intent,
        "challengeId": challenge.id,
        "challengeFormat": "mpp",
        "realm": challenge.realm or None,
        "currency": r.get("currency"),
        "recipient": r.get("recipient"),
        "chainId": details.get("chainId"),
        "amountAtomic": str(r.get("amount")) if r.get("amount") is not None else None,
    }
    if step is None:
        return detail
    payload = step["payload"]
    source = str(step.get("source") or "")
    if source.startswith("did:pkh:eip155:") and source.count(":") == 4:  # who paid, on which chain
        _, _, _, chain, payer = source.split(":")
        detail["payer"] = payer
        if chain.isdigit():
            detail["chainId"] = int(chain)
    descriptor = payload.get("descriptor")
    channel = payload.get("channelId")
    candidates = [details.get("escrowContract"), details.get("escrow"), _escrow.PRECOMPILE]
    escrow = _escrow.escrow_of(descriptor, channel, detail.get("chainId"), candidates)
    detail.update(
        sessionAction=step["action"],
        channelId=channel,
        escrow=escrow or next(c for c in candidates if c),
        authorizedSigner=_escrow.signer_of(descriptor),
        txHash=(step.get("answer") or {}).get("txHash"),
    )
    if step.get("problem", {}).get("type"):
        detail["problemType"] = problem_type(step["problem"])
        detail["problemDetail"] = step["problem"].get("detail")
    return detail


def _step_outcome(step: dict, kind: str, amount: dict, detail: dict) -> Outcome:
    """Map the seller's answer to one session step to its outcome."""
    lost, status = step.get("lost"), step.get("status")
    if lost is not None or status is None:
        code = ErrorCode.TIMEOUT if "Timeout" in type(lost).__name__ else ErrorCode.RAIL_UNAVAILABLE
        if lost is not None:
            detail["errorMessage"] = f"{type(lost).__name__}: {lost}"
        return _unknown(code, Stage.SUBMIT, "sent; no reply: the seller may have it")
    if 200 <= status < 300:
        if kind == "request":
            return Outcome(
                status=Status.PENDING,
                stage=Stage.SETTLE,
                finality_class=FinalityClass.NONE,
                pending_reason=PendingReason.COUNTERPARTY,
                expires_at=datetime.now(UTC) + SESSION_WINDOW,
            )
        tx = (step.get("answer") or {}).get("txHash")
        if tx:
            return Outcome.escrowed(tx, Money(**amount))
        return _unknown(ErrorCode.RAIL_UNAVAILABLE, Stage.SETTLE, "accepted, but the answer names no transaction")
    if status >= 500 or 300 <= status < 400 or step.get("channel_named"):
        return _unknown(ErrorCode.RAIL_UNAVAILABLE, Stage.SETTLE, f"the seller answered {status}: it may have it")
    problem = step.get("problem") or {}
    if status in (402, 410):  # turned down: why, by its problem (410: the channel is gone)
        return problem_outcome(problem)
    if status == 403:
        return Outcome.failed(ErrorCode.COUNTERPARTY_REJECTED, Stage.AUTHORIZE, message=problem.get("detail") or None)
    return Outcome.failed(ErrorCode.COUNTERPARTY_REJECTED, Stage.SETTLE, message=problem.get("detail") or None)
