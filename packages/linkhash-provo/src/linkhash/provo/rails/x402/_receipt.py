"""From what the payment() block recorded to one signed receipt: the offer, the outcome, the amounts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from typing import TYPE_CHECKING, cast

from linkhash.core.canonical import canonicalize, i_json, sha256_hex_prefixed
from linkhash.core.signing import RecordSigner

from ..._internal._replay import answered_at
from ..._internal.block._receipts import block_receipt, money
from ..._internal.block._refusing import refused_outcome
from ...spec.models import EXACT, Money, holdable
from ...spec.outcome import ErrorCode, FinalityClass, Outcome, PendingReason, Stage, Status
from ...spec.receipt import Receipt, allowed_detail
from .._logged import logged
from ._balance import holding
from ._common import ANSWER_KEYS, DEBUG_DETAIL_KEYS, RAIL_DETAIL_KEYS, _atomic, _unknown, token
from ._outcome import (
    SIMULATION_FAILED,
    no_reply,
    refused_after_sending,
    refused_settle,
    sdk_refusal,
    seller_error,
    settle_answer,
)

if TYPE_CHECKING:
    from ..._internal.block._block_state import BlockState
    from ._common import HttpResponse, Requirements


class _Receipts:
    """Writes the block's receipt from what the attachment recorded (mixed into the attachment)."""

    signer: RecordSigner  # the attachment's: its key, its tokens, whether the SDK's spend controls are on
    assets: dict
    sdk_spend_controls: bool

    @staticmethod
    def _forget_answer(state: BlockState) -> None:
        state.settle = state.response = None

    forgets = (_forget_answer,)

    def finish_block(self, state: BlockState, error: BaseException | None) -> Receipt | list[Receipt] | None:
        if state.batch is not None and state.sent:  # a payment channel's: one receipt per step
            return self._batch_receipts(state)
        outcome, offer, detail = self._outcome(state, state.response, error)
        if outcome is None:
            return None
        return self._receipt(state, offer, outcome, detail)

    def _outcome(
        self, state: BlockState, response: HttpResponse | None, error: BaseException | None
    ) -> tuple[Outcome | None, dict | None, dict]:
        """(outcome, offer, railDetail) from what the hooks saw, or (None, ...) when
        no payment was asked for."""
        req = state.requirements
        offer = self.offer_of(req, state) if req is not None else None
        detail = {"rail": "x402", "sdkSpendControls": self.sdk_spend_controls}
        if req is not None:
            detail.update(network=str(req.network), scheme=req.scheme, asset=req.asset, payTo=req.pay_to)
            detail.update(state.lookup or {})  # once sent: how to find it on-chain
        outcome = self._before_sending(state, req, error, detail) or self._after_sending(
            state, req, offer, response, detail
        )
        return self._told_apart(outcome, req, detail), offer, detail

    def _told_apart(self, outcome: Outcome | None, req: Requirements | None, detail: dict) -> Outcome | None:
        """A dry run the chain refused (simulation_failed, which doesn't say why): the payer's balance of the token,
        read on the chain (the attachment's rpc), tells too little of it (insufficient_funds) from any other refusal,
        which stays as it was. Unread (no RPC, or the node didn't answer), it stays too."""
        error = getattr(outcome, "error", None)
        if (
            req is None
            or error is None
            or error.code != ErrorCode.COUNTERPARTY_REJECTED
            or SIMULATION_FAILED not in str(error.message or "").lower()
        ):
            return outcome
        network, asset = str(req.network), str(req.asset)
        held = holding(network, getattr(self, "rpc", {}).get(network), detail.get("payer"), asset)
        asked = _atomic(req)
        if held is None or asked is None or held >= asked:
            return outcome
        symbol, decimals = self._token(asset, network)

        def said(n: int) -> str:
            if decimals is None:
                return f"{n} units"
            with localcontext(EXACT):  # whatever precision the host set
                return f"{Decimal(n).scaleb(-decimals).normalize():f} {symbol}"

        return Outcome.failed(
            ErrorCode.INSUFFICIENT_FUNDS,
            Stage.AUTHORIZE,
            message=f"the payer holds {said(held)}, less than the {said(asked)} asked (read on the chain after "
            f"its dry run failed: {error.message})",
        )

    def _before_sending(
        self, state: BlockState, req: Requirements | None, error: BaseException | None, detail: dict
    ) -> Outcome | None:
        """The outcome when nothing was sent: refused by the SDK, stopped by Provo,
        or no payment created. None when the payment was sent (or never asked for)."""
        if denied := refused_outcome(state):  # a policy said no (or a mandate, with none), before signing
            detail["refusedBy"] = "provo_policy"
            return denied
        if state.refused is not None:  # the SDK, or a before-payment hook of yours, refused before signing
            by = detail["refusedBy"] = state.refused_by or "x402_sdk"
            who = "the x402 SDK" if by == "x402_sdk" else "your before-payment hook"
            message = f"refused by {who} before signing: " + state.refused
            if state.controls_denied:  # the payer's own policy said no
                return Outcome.policy_blocked(decision_id=state.controls_denied, message=message)
            code, _ = sdk_refusal(state.refused)
            return Outcome.failed(code, Stage.VALIDATE, message=message, rail_detail=detail)
        if state.aborted is not None:  # Provo stopped it before signing
            return Outcome.failed(ErrorCode.VALIDATION_FAILED, Stage.VALIDATE, message=state.aborted)
        if req is None and error is not None:
            why = f"request failed before any payment ({type(error).__name__})"
            return Outcome.failed(ErrorCode.RAIL_UNAVAILABLE, Stage.VALIDATE, message=why)
        if req is not None and not state.sent:  # asked, but no payment was created
            raised = state.creation_error or (type(error).__name__ if error else "unknown")  # what raised
            why = f"no payment was created ({raised})"
            return Outcome.failed(ErrorCode.VALIDATION_FAILED, Stage.VALIDATE, message=why)
        return None

    def _after_sending(
        self,
        state: BlockState,
        req: Requirements | None,
        offer: dict | None,
        response: HttpResponse | None,
        detail: dict,
    ) -> Outcome | None:
        """The outcome once the payment was sent: from the facilitator's settle
        response, a fresh 402, or no usable reply. None when no payment was asked for."""
        if req is None:
            return None
        settle = state.settle
        if settle is not None:
            for k, v in settle.items():  # the facilitator's words, but never over what was signed or offered
                if v is not None and k in ANSWER_KEYS:
                    detail.setdefault(k, v)
            return self._settle_outcome(settle, req, cast("dict", offer))  # req's offer: there is one
        if response is not None and response.status_code == 402:  # refused after it was sent
            said = seller_error(response)
            if said:
                detail["sellerError"] = said
            return refused_after_sending(response, str(req.network), str(req.asset), _atomic(req))
        return no_reply(response.status_code if response is not None else None)

    def _settle_outcome(self, settle: dict, req: Requirements, offer: dict) -> Outcome:
        return settle_answer(settle, str(req.scheme), offer["amount"], self._reported(settle, req))

    def _receipt(self, state: BlockState, offer: dict | None, outcome: Outcome, detail: dict) -> Receipt:
        kept, debug = allowed_detail(detail, RAIL_DETAIL_KEYS, DEBUG_DETAIL_KEYS)
        req = state.requirements
        signed = (state.lookup or {}).get("amountAtomic")  # set once the payment was signed
        settle = state.settle or {}
        receipt = block_receipt(
            state,
            self.signer,
            rail="x402",
            outcome=outcome,
            url=state.url or state.resource_url,
            max_money=self._money(signed, cast("Requirements", req)) if signed is not None else None,  # signed: asked
            offer=offer,
            rail_detail=kept,
            amount_reported=self._reported(settle, req) if req is not None else None,
        )
        return logged(receipt, debug)

    def _batch_receipts(self, state: BlockState) -> list[Receipt]:
        """A batch-settlement block's receipts, oldest first, the second linked after the first: its deposit's
        (escrowed, or what happened to it) when the payment deposited, then the paid request's (pending: its
        voucher is the receiver's to claim from escrow). The seller turning a deposit away took its voucher too."""
        req, b, settle, response = state.requirements, state.batch, state.settle, state.response
        assert b is not None  # a batch-settlement block records its step
        offer = self.offer_of(req, state)
        network = str(req.network)
        base = {
            "rail": "x402",
            "sdkSpendControls": self.sdk_spend_controls,
            "network": network,
            "scheme": req.scheme,
            "asset": req.asset,
            "payTo": req.pay_to,
            "channelId": b["channelId"],
            "escrow": b["escrow"],
            "chainId": int(network.split(":")[1]) if network.startswith("eip155:") else None,
            "payerAuthorizer": b["payerAuthorizer"],
            "receiver": b["receiver"],
        }
        made: list[Receipt] = []
        if b["deposit"] is not None:
            amount = self._money(b["deposit"], req)
            detail = {**base, "channelAction": "deposit", "amountAtomic": str(b["deposit"])}
            detail["depositMethod"] = b["depositMethod"]
            outcome = self._deposit_outcome(settle, response, amount, detail)
            made.append(self._step_receipt(state, outcome, {**offer, "amount": amount}, amount, detail, True, None))
            if outcome.status is Status.FAILED:
                return made
        extra = (settle or {}).get("extra") or {}
        detail = {**base, "channelAction": "voucher", "cumulativeAmount": b["cumulative"]}
        detail["voucherSignature"] = b["signature"]
        charged = (extra.get("channelState") or {}).get("chargedCumulativeAmount")
        if (
            (settle or {}).get("success")
            and not b.get("unread")
            and _counted(charged, extra.get("chargedAmount"), b, req)
        ):
            detail["acceptedCumulative"] = charged
        if extra.get("chargedAmount") is not None:
            detail["chargedAmount"] = str(extra["chargedAmount"])
        outcome = self._voucher_outcome(settle, response, req, detail)
        prev = made[-1].receipt_hash if made else None
        made.append(self._step_receipt(state, outcome, offer, offer["amount"], detail, False, prev))
        return made

    def _deposit_outcome(
        self, settle: dict | None, response: HttpResponse | None, amount: dict, detail: dict
    ) -> Outcome:
        """What the seller's answer says the deposit did: moved into escrow (its transaction), refused, or unknown."""
        if settle is not None and settle.get("success"):
            tx = settle.get("transaction") or None
            if tx is None:
                return _unknown(ErrorCode.RAIL_UNAVAILABLE, Stage.SETTLE, "accepted, but no deposit transaction named")
            detail["txHash"] = tx
            return Outcome.escrowed(tx, Money(**amount))
        return self._refused_step(settle, response, detail) or _unknown(
            ErrorCode.RAIL_UNAVAILABLE, Stage.SUBMIT, "sent; no reply: the deposit may have moved"
        )

    def _voucher_outcome(
        self, settle: dict | None, response: HttpResponse | None, req: Requirements, detail: dict
    ) -> Outcome:
        """The paid request: pending once the seller took its voucher (the receiver claims it from escrow, later),
        until the payer could take the deposit back (the channel's withdraw delay); else refused, or unknown."""
        if settle is not None and settle.get("success"):
            window = int((req.extra or {}).get("withdrawDelay") or 86400)
            return Outcome(
                status=Status.PENDING,
                stage=Stage.SETTLE,
                finality_class=FinalityClass.NONE,
                pending_reason=PendingReason.COUNTERPARTY,
                expires_at=datetime.now(UTC) + timedelta(seconds=window),
            )
        return self._refused_step(settle, response, detail) or _unknown(
            ErrorCode.RAIL_UNAVAILABLE, Stage.SUBMIT, "sent; no reply: the seller may have its voucher"
        )

    def _refused_step(self, settle: dict | None, response: HttpResponse | None, detail: dict) -> Outcome | None:
        """The seller's or the facilitator's refusal, when the answer is one, else None. Nothing moved, unless the
        facilitator's answer says it may have (refused_settle)."""
        if settle is not None:  # settle failed: the facilitator's reason
            reason = settle.get("errorReason") or ""
            detail["errorReason"] = reason or None
            return refused_settle(reason, settle.get("transaction") or None, settle.get("errorMessage"))
        if response is not None and response.status_code == 402:  # a fresh 402: refused after it was sent
            said = seller_error(response)
            if said:
                detail["sellerError"] = said
            return Outcome.failed(ErrorCode.CREDENTIAL_INVALID, Stage.VALIDATE, message=said)
        return None

    def _step_receipt(
        self,
        state: BlockState,
        outcome: Outcome,
        offer: dict,
        amount: dict,
        detail: dict,
        decided: bool,
        prev: str | None,
    ) -> Receipt:
        kept, debug = allowed_detail(detail, RAIL_DETAIL_KEYS, DEBUG_DETAIL_KEYS)
        return logged(
            block_receipt(
                state,
                self.signer,
                rail="x402",
                outcome=outcome,
                prev_hash=prev,
                decided=decided,  # what was decided is the deposit; a request spends from it
                url=state.url or state.resource_url,
                max_money=amount,
                offer=offer,
                rail_detail=kept,
            ),
            debug,
        )

    def offer_of(self, req: Requirements, state: BlockState) -> dict:
        """The seller's terms, as the receipt says them. An x402 seller gives no expiry time, only how long its terms
        hold (max_timeout_seconds): counted from when its 402 reached Provo (_offered_at), so every offer read from
        one answer says the same: a payment's decision and its receipt, a quote and pay(q)'s receipt."""
        atomic = _atomic(req)
        expires = _offered_at(state) + timedelta(seconds=int(req.max_timeout_seconds or 60))
        extra = getattr(req, "extra", None) or {}
        # only EVM tokens move by Permit2, and the SDK ignores it for x402 version 1, whose networks aren't CAIP-2 names
        by_permit2 = str(req.network).startswith("eip155:") and extra.get("assetTransferMethod") == "permit2"
        return {
            "amount": holdable(self._money(atomic, req)),
            "network": str(req.network),
            "payTo": req.pay_to,
            # the seller's terms as sent: their free-form extra may carry a float, which a receipt can't
            "offerRef": sha256_hex_prefixed(
                canonicalize(i_json(req.model_dump(by_alias=True, mode="json")), allow_floats=True)
            ),
            "expires": expires.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "decimals": self._token(req.asset, str(req.network))[1],
            "asset": req.asset,  # the token's contract, for a vault to check what it signs; not in the receipt
            "transferMethod": "permit2" if by_permit2 else None,
        }

    def _money(self, atomic: int | str, req: Requirements) -> dict:
        """An atomic amount of req's token, as a Money dict."""
        symbol, decimals = self._token(req.asset, str(req.network))
        return money(atomic, decimals, symbol)

    def _reported(self, settle: dict, req: Requirements) -> dict | None:
        """The facilitator's own report of the settled amount, when it gives one."""
        raw = settle.get("amount")
        try:
            return holdable(self._money(int(raw), req)) if raw not in (None, "") else None
        except (TypeError, ValueError):
            return None

    def _token(self, asset: str, network: str) -> tuple[str, int | None]:
        return token(asset, network, self.assets)


def _offered_at(state: BlockState) -> datetime:
    """When the seller's 402 reached Provo, kept on the block once read: the answer replayed to the SDK (Provo asked
    the seller once: quote() and pay() do, and pay(q) replays its quote's), else the first time the hooks saw it (the
    SDK asked itself, a moment before). Not the deadline the SDK signs (validBefore): that counts from signing."""
    if state.offered_at is None:
        state.offered_at = answered_at() or datetime.now(UTC)
    return state.offered_at


def _counted(total: object, charged: object, batch: dict, req: Requirements) -> bool:
    """Whether the SDK takes the answer's running total as its own: the one before this request, plus what it says it
    charged, at most the price. Else the SDK stays where it was."""
    if not all(isinstance(n, str) and n.isascii() and n.isdecimal() for n in (total, charged)):
        return False
    price, most = _atomic(req), int(batch["cumulative"])
    return int(str(charged)) <= price and int(str(total)) == most - price + int(str(charged))
