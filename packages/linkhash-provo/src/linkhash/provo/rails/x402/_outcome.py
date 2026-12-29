"""Turn the x402 SDK's and the facilitator's answers into payment outcomes."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from ..._internal.block._refusing import unknown
from ...spec.models import Money, holdable
from ...spec.outcome import RECONCILE_WINDOW, ErrorCode, FinalityClass, Outcome, PendingReason, Stage, Status

if TYPE_CHECKING:
    from ._common import HttpResponse, Requirements

# Why the SDK refused before signing (its NoMatchingRequirementsError). Its spend controls and payment policies are
# the payer's built-in policy, so their refusals are policy_blocked (policy_denied), with the reason in the verdict.
# The rest are capability refusals. The SDK words each refusal differently (x402 2.28.0, pinned by the tests);
# unknown wording keeps the SDK's text, as validation_failed.
SDK_REFUSALS = [
    ("match registered schemes", ErrorCode.UNSUPPORTED_CAPABILITY, "no scheme for the seller's network or scheme"),
    ("recognized paymentFlow", ErrorCode.UNSUPPORTED_CAPABILITY, "a payment flow this client can't do"),
    (
        "spend_controls.allowed_assets max_amount_per_payment",
        ErrorCode.POLICY_DENIED,
        "over your SDK cap for that token",
    ),
    ("spend_controls.max_amount_per_payment", ErrorCode.POLICY_DENIED, "over your SDK cap per payment"),
    (
        "only default assets or entries in spend_controls.allowed_assets",
        ErrorCode.POLICY_DENIED,
        "a token your SDK spend controls don't allow",
    ),
    ("filtered out by policies", ErrorCode.POLICY_DENIED, "a payment policy you registered on the client"),
]


def sdk_refusal(message: str) -> tuple[ErrorCode, str]:
    """Return `(error code, reason)` for an SDK refusal's wording.

    Args:
        message: the refusal's message, as the x402 SDK worded it.
    """
    for text, code, reason in SDK_REFUSALS:
        if text in message:
            return code, reason
    return ErrorCode.VALIDATION_FAILED, "refused by the x402 SDK"


def sdk_refusal_code(message: str) -> ErrorCode:
    """Return the error code for an SDK refusal's wording."""
    return sdk_refusal(message)[0]


# Reasons the words below would misread (x402 2.28.0's names): whose balance is short, and what is; and the
# facilitator's own failures before it sent anything, which are its fault, not the seller's (rail_unavailable: ask
# again).
MISREAD = {
    "facilitator_insufficient_balance": (ErrorCode.RAIL_UNAVAILABLE, Stage.AUTHORIZE),  # TON: the facilitator's own
    "invalid_exact_svm_payload_amount_insufficient": (ErrorCode.CREDENTIAL_INVALID, Stage.AUTHORIZE),  # pays too little
    "invalid_upto_evm_payload": (ErrorCode.CREDENTIAL_INVALID, Stage.AUTHORIZE),  # a malformed payload
    "invalid_upto_evm_required_amount": (ErrorCode.CREDENTIAL_INVALID, Stage.AUTHORIZE),  # authorizes too little
    # Cardano (x402 2.28.0): its facilitator couldn't read the chain to check the payment, before sending anything
    "exact_cardano_facilitator_chain_lookup_failed": (ErrorCode.RAIL_UNAVAILABLE, Stage.AUTHORIZE),
    "exact_cardano_facilitator_evidence_unavailable": (ErrorCode.RAIL_UNAVAILABLE, Stage.AUTHORIZE),
    "exact_cardano_facilitator_input_value_unavailable": (ErrorCode.RAIL_UNAVAILABLE, Stage.AUTHORIZE),
}

# Refused, yet this payment may have moved: its authorization is spent on chain (the SDK's client draws every nonce
# at random, so by this payment), the facilitator holds this very transaction already, or it sent one and never saw
# its receipt (x402 2.28.0's names: its own facilitators name that transaction instead, but another may not).
MAY_HAVE_MOVED = frozenset(
    {
        "invalid_exact_evm_nonce_already_used",
        "duplicate_settlement",
        "invalid_batch_settlement_evm_wait_for_receipt_failed",
    }
)

# The facilitator's own transaction failed, and it names none: its node refused it, or it never went through. That
# is the facilitator's fault, not the payer's, and nothing moved, so asking again may work: rail_unavailable. x402's
# names for it end so (transaction_failed, invalid_upto_evm_transaction_failed, erc20_approval_tx_failed, a channel's
# ..._deposit_transaction_failed), and so does x402.org's invalid_exact_evm_transaction_failed, which x402 doesn't
# declare. If it names its transaction, it may have moved (refused_settle). So it may if its send timed out, since
# the node may have taken it; its words say so, after the reason's name (x402.org) or in errorMessage (x402's own).
NOT_SENT = ("transaction_failed", "tx_failed", "broadcast_failed")
TIMED_OUT = ("timed out", "timeout", "took too long")
# The facilitator simulated the signed transaction and the chain would refuse it (x402's
# invalid_exact_svm_transaction_simulation_failed): signed as asked, so the payment failed, not its credential.
# Nothing moved; why the chain refused it, the facilitator doesn't say (on Solana, often too little of the token).
SIMULATION_FAILED = "simulation_failed"


def reason_name(reason: str | None) -> str:
    """A facilitator's errorReason, its name only: some write words after it (x402.org: "name: its node's words")."""
    return str(reason or "").split(":", 1)[0].strip().lower()


def settle_refusal(reason: str) -> tuple[ErrorCode, Stage]:
    """Return `(error code, stage)` for a facilitator's refusal to settle, before broadcast, by its errorReason.

    Nothing moved. Sections 7 and 10.1 of the outcome vocabulary define the codes.

    Args:
        reason: the facilitator's errorReason.
    """
    r, name = (reason or "").lower(), reason_name(reason)
    if name in MISREAD:
        return MISREAD[name]
    if name.endswith(NOT_SENT):  # the facilitator's own transaction, which it doesn't name: before the words below
        return ErrorCode.RAIL_UNAVAILABLE, Stage.AUTHORIZE
    if "insufficient" in r:
        return ErrorCode.INSUFFICIENT_FUNDS, Stage.SETTLE
    if SIMULATION_FAILED in r:  # signed as asked, and the chain wouldn't take it: the payment failed, not a credential
        return ErrorCode.COUNTERPARTY_REJECTED, Stage.AUTHORIZE
    if "valid_before" in r or "expired" in r or "deadline" in r:  # the authorization ran out (section 10.1)
        return ErrorCode.CREDENTIAL_EXPIRED, Stage.AUTHORIZE
    if any(w in r for w in ("signature", "nonce", "invalid_payload", "invalid_exact", "valid_after", "not_yet_valid")):
        return ErrorCode.CREDENTIAL_INVALID, Stage.AUTHORIZE  # malformed, mis-signed, replayed, not valid yet
    return ErrorCode.COUNTERPARTY_REJECTED, Stage.SETTLE


def broadcast_pending(reason: str, tx: str | None) -> Outcome | None:
    """Return a pending outcome for a settle answer of `settlement_pending` that names its transaction, else None.

    That is x402's word for a transaction sent and not yet confirmed. The outcome is pending on the network (stage
    `submit`, finality `conditional`, the transaction as `railReference`) until `resolve()` reads the chain. Without a
    transaction, the answer can't say it was sent.
    """
    if reason_name(reason) != "settlement_pending" or not tx:
        return None
    return Outcome(
        status=Status.PENDING,
        stage=Stage.SUBMIT,
        finality_class=FinalityClass.CONDITIONAL,
        pending_reason=PendingReason.NETWORK,
        expires_at=datetime.now(UTC) + RECONCILE_WINDOW,
        rail_reference=tx,
    )


def settle_answer(settle: dict, scheme: str, offered: dict, reported: dict | None) -> Outcome:
    """Return the outcome of the facilitator's settle answer.

    Settled with its transaction, pending on the network while it isn't confirmed, else as `refused_settle()` reads its
    errorReason. `exact` moves the offered amount; `upto` and other schemes move what the facilitator reports.

    Args:
        settle: The facilitator's `SettleResponse`, by its JSON names.
        scheme: The offer's scheme.
        offered: The offer's amount, as a Money dict.
        reported: The amount the facilitator reports, if any.
    """
    tx = settle.get("transaction") or None
    reason = settle.get("errorReason") or ""
    if settle.get("success"):
        if tx is None:  # success, but no transaction to point to
            return unknown(ErrorCode.RAIL_UNAVAILABLE, Stage.SETTLE, "settled, but no transaction was reported")
        if scheme == "exact" and holdable(offered) is None:
            return unknown(ErrorCode.RAIL_UNAVAILABLE, Stage.SETTLE, "settled, but the price can't be read", tx)
        if scheme == "exact":  # the payer signed one amount, and the chain moves exactly that
            return Outcome.settled(tx, Money(**offered), finality_class=FinalityClass.IRREVERSIBLE)
        if reported is None:  # upto and others: only the facilitator knows how much
            return unknown(ErrorCode.RAIL_UNAVAILABLE, Stage.SETTLE, "settled, but no amount was reported", tx)
        return Outcome.settled(tx, Money(**reported), finality_class=FinalityClass.IRREVERSIBLE)
    if (pending := broadcast_pending(reason, tx)) is not None:
        return pending  # sent, not yet confirmed: railDetail keeps the facilitator's errorReason
    return refused_settle(reason, tx, settle.get("errorMessage"))


def no_reply(status: int | None) -> Outcome:
    """Return `settlement_unknown` for a paid request with no settlement reply: it was sent, so it may have moved.

    Args:
        status: The reply's HTTP status, or None for no answer at all.
    """
    said = f"no settlement reply (HTTP {status})" if status is not None else "no settlement reply"
    return unknown(ErrorCode.RAIL_UNAVAILABLE, Stage.SUBMIT, said)


def refused_settle(reason: str, tx: str | None, message: str | None = None) -> Outcome:
    """Return the outcome of a settle answer of `success: false`.

    Refused before anything was sent, it failed, by its errorReason. But if the payment may have moved, it is
    `settlement_unknown` and `resolve()` reads the chain: still pending at the facilitator, naming a transaction it
    sent, saying this authorization is used or already being settled, or saying its send timed out.

    Args:
        reason: The facilitator's errorReason.
        tx: The transaction it names, if any.
        message: Its errorMessage, if any.
    """
    name = reason_name(reason)
    if name == "settlement_pending":
        return unknown(ErrorCode.TIMEOUT, Stage.SETTLE, "settlement pending at the facilitator", tx)
    if tx is not None:
        return unknown(ErrorCode.RAIL_UNAVAILABLE, Stage.SETTLE, f"{reason or 'refused'}, after it sent {tx}", tx)
    if name in MAY_HAVE_MOVED:
        return unknown(ErrorCode.RAIL_UNAVAILABLE, Stage.SETTLE, f"{reason}: this payment may have settled already")
    if name.endswith(NOT_SENT) and any(w in f"{reason} {message or ''}".lower() for w in TIMED_OUT):
        return unknown(ErrorCode.TIMEOUT, Stage.SUBMIT, f"{reason}: its send timed out, so the node may have taken it")
    code, stage = settle_refusal(reason)
    return Outcome.failed(code, stage, message=reason or None)


def seller_error(response: HttpResponse) -> str | None:
    """Return what a seller said when it answered a sent payment with a fresh 402, or None.

    That is x402's PaymentRequired error, from the `PAYMENT-REQUIRED` header (v2) or the JSON body (v1), cut to 256
    characters.
    """
    said = _asked_again(response)[0]
    return str(said)[:256] if said else None


def _asked_again(response: HttpResponse) -> tuple[object, list[tuple[str, str, int]]]:
    """Return `(the seller's error, what it asks now)` from a fresh 402 after a payment was sent.

    Each offer is `(network, asset, atomic amount)`. `(None, [])` when it can't be read.
    """
    try:
        header = response.headers.get("PAYMENT-REQUIRED")
        if header:
            from x402.http.utils import decode_payment_required_header
            from x402.schemas import PaymentRequirementsV1

            def atomic(a: Requirements) -> int:  # version 1 (which the header may carry too) names it maxAmountRequired
                return int(a.max_amount_required if isinstance(a, PaymentRequirementsV1) else a.amount)

            asked = decode_payment_required_header(header)
            return asked.error, [(str(a.network), str(a.asset), atomic(a)) for a in asked.accepts or []]
        body = response.json()
        if not isinstance(body, dict):
            return None, []
        offers = [
            (str(a.get("network")), str(a.get("asset")), int(a["maxAmountRequired"]))
            for a in body.get("accepts") or []
            if isinstance(a, dict) and str(a.get("maxAmountRequired", "")).isdigit()
        ]
        return body.get("error"), offers
    except Exception:  # unreadable: the receipt is the same, without the seller's words
        return None, []


def refused_after_sending(response: HttpResponse, network: str, asset: str, signed: int) -> Outcome:
    """Return the outcome of a seller answering a sent payment with a fresh 402, read from its response."""
    said, offers = _asked_again(response)
    return asked_again(said, offers, network, asset, signed)


def asked_again(said: object, offers: list[tuple[str, str, int]], network: str, asset: str, signed: int) -> Outcome:
    """Return the outcome of a seller answering a sent payment with a fresh 402. Nothing settled.

    If it now asks more than was signed for the same token, the payment's ceiling, it is `price_exceeded`. If its error
    names a short balance, `insufficient_funds`; an expired authorization, `credential_expired`. Otherwise it didn't
    take the payment: `credential_invalid`.

    Args:
        said: The seller's error.
        offers: What it asks now, `(network, asset, atomic amount)` each.
        network: The network of the payment that was sent.
        asset: Its token.
        signed: The atomic amount signed.
    """
    words = str(said)[:256] if said else None
    if any(n == network and a.lower() == asset.lower() and amount > signed for n, a, amount in offers):
        return Outcome.failed(ErrorCode.PRICE_EXCEEDED, Stage.AUTHORIZE, message=words or "the seller now asks more")
    r = (words or "").lower()
    if "insufficient" in r:
        return Outcome.failed(ErrorCode.INSUFFICIENT_FUNDS, Stage.AUTHORIZE, message=words)
    if "valid_before" in r or "expired" in r:
        return Outcome.failed(ErrorCode.CREDENTIAL_EXPIRED, Stage.AUTHORIZE, message=words)
    if SIMULATION_FAILED in r:  # signed as asked, and the chain wouldn't take it: the payment failed
        return Outcome.failed(ErrorCode.COUNTERPARTY_REJECTED, Stage.AUTHORIZE, message=words)
    return Outcome.failed(ErrorCode.CREDENTIAL_INVALID, Stage.VALIDATE, message=words)
