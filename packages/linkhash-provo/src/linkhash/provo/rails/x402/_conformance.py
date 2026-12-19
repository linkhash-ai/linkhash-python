"""Map x402 events to outcomes for the outcome vocabulary's conformance vectors (specs/pov-vectors/x402.json), with
the same functions x402's receipts use. `provo pov-conformance` checks them.
"""

from __future__ import annotations

from ..._adapters._conformance import as_carried
from ...spec._ids import new_decision_id
from ...spec.outcome import ErrorCode, Outcome, Stage
from ._outcome import asked_again, no_reply, sdk_refusal, settle_answer


def pov_outcome(event: dict) -> Outcome:
    """Return the outcome an x402 event implies.

    `event["event"]` names the kind of event:

    - `"settle"`: the facilitator's settle answer. `settle` is its `SettleResponse` by its JSON names, `scheme` and
      `amount` (a Money dict) describe the offer, and `reported` is the amount the facilitator reports, if any.
    - `"payment_required_after_payment"`: the seller answered the payment with a fresh 402. `error` is its words,
      `asks` what it asks now and `signed` what was signed, each with network, asset and an atomic amount.
    - `"no_reply_after_payment"`: the paid request got no settlement reply. `status` is its HTTP status, if any.
    - `"client_refused"`: the payer's x402 client refused before signing; `message` is its words.

    Args:
        event: The conformance vector's event.

    Returns:
        The outcome, as a receipt would carry it.

    Raises:
        ValueError: An event kind this adapter doesn't read.
    """
    kind = event.get("event")
    if kind == "settle":
        return as_carried(
            settle_answer(event["settle"], event.get("scheme", "exact"), event["amount"], event.get("reported"))
        )
    if kind == "payment_required_after_payment":
        signed = event["signed"]
        asks = [(a["network"], a["asset"], int(a["amount"])) for a in event.get("asks") or ()]
        return as_carried(
            asked_again(event.get("error"), asks, signed["network"], signed["asset"], int(signed["amount"]))
        )
    if kind == "no_reply_after_payment":
        return as_carried(no_reply(event.get("status")))
    if kind == "client_refused":
        code, _ = sdk_refusal(event["message"])
        if code is ErrorCode.POLICY_DENIED:  # the payer's own controls: its decision
            return as_carried(Outcome.policy_blocked(decision_id=new_decision_id(), message=event["message"]))
        return as_carried(Outcome.failed(code, Stage.VALIDATE, message=event["message"]))
    raise ValueError(f"an x402 event this adapter doesn't read: {kind!r}")
