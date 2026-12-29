"""pympp's refusals and MPP's problem types, mapped to the outcome vocabulary's codes."""

from __future__ import annotations

from typing import TYPE_CHECKING

from linkhash.core.times import parse_rfc3339

from ..._internal.block._refusing import unknown
from ...spec.models import Money, holdable
from ...spec.outcome import ErrorCode, FinalityClass, Outcome, PendingReason, Stage, Status

if TYPE_CHECKING:
    from collections.abc import Iterable

# Why a method refused before paying, by pympp 0.22.0's wording (the tests pin it). A method's caps and allowlists
# are the payer's own policy (receipt format, section 3.5).
REFUSALS = [
    ("exceeds max_amount", ErrorCode.POLICY_DENIED, "over the method's max_amount"),
    ("exceeds max_atomic_amount", ErrorCode.POLICY_DENIED, "over the method's max_amount"),
    ("not allowed", ErrorCode.POLICY_DENIED, "outside the method's allowed chains, currencies or origins"),
    ("not in the client's expected recipients", ErrorCode.POLICY_DENIED, "a recipient the method doesn't expect"),
    ("but client is restricted to", ErrorCode.POLICY_DENIED, "a chain the method isn't restricted to"),
    ("not a currency the client pinned", ErrorCode.POLICY_DENIED, "a currency the method's caps aren't pinned to"),
    ("does not sign zero-amount", ErrorCode.POLICY_DENIED, "a zero-amount offer"),
    ("exceeds local maxDeposit", ErrorCode.POLICY_DENIED, "over the session's max_deposit"),
    ("below request amount", ErrorCode.POLICY_DENIED, "the session's max_deposit is below the price"),
    ("configure trusted_tempo_realms", ErrorCode.POLICY_DENIED, "a realm the method doesn't trust"),
    ("exceeds payer fee policy", ErrorCode.POLICY_DENIED, "a fee over the payer's fee policy"),
    ("exceeds payer total-fee budget", ErrorCode.POLICY_DENIED, "over the payer's total-fee budget"),
    ("Unexpected session recipient", ErrorCode.POLICY_DENIED, "a session recipient the method doesn't expect"),
    ("No account configured", ErrorCode.RAIL_NOT_CONFIGURED, "the method has no account to sign with"),
    ("No create_token callback configured", ErrorCode.RAIL_NOT_CONFIGURED, "the method has no token callback"),
    ("require a funded", ErrorCode.INSUFFICIENT_FUNDS, "no funds for the transaction's fees"),
    ("Session deposit cannot cover", ErrorCode.INSUFFICIENT_FUNDS, "the session's deposit can't cover it"),
    ("does not support", ErrorCode.UNSUPPORTED_CAPABILITY, "a payment mode or split the method can't do"),
    ("do not support", ErrorCode.UNSUPPORTED_CAPABILITY, "a payment split the method can't do"),
    ("names no known mode", ErrorCode.UNSUPPORTED_CAPABILITY, "a payment mode the method can't do"),
    ("is not accepted by this challenge", ErrorCode.UNSUPPORTED_CAPABILITY, "a signature the challenge won't take"),
    ("Unsupported intent", ErrorCode.UNSUPPORTED_CAPABILITY, "an intent the method can't pay"),
    ("signing is not implemented", ErrorCode.UNSUPPORTED_CAPABILITY, "a signing method the method can't do"),
    ("cannot be reused", ErrorCode.CREDENTIAL_EXPIRED, "the channel can't be used again: open another"),
    ("request a new challenge", ErrorCode.CREDENTIAL_EXPIRED, "the challenge expires too soon: ask for a new one"),
]


# A paid request answered with a problem (outcome vocabulary, section 10.2), by its RFC 9457 type: the path after
# /problems/.
PROBLEMS = {
    "malformed-credential": (ErrorCode.VALIDATION_FAILED, Stage.VALIDATE),
    "invalid-challenge": (ErrorCode.CREDENTIAL_EXPIRED, Stage.AUTHORIZE),
    "payment-expired": (ErrorCode.CREDENTIAL_EXPIRED, Stage.AUTHORIZE),
    "payment-insufficient": (ErrorCode.INSUFFICIENT_FUNDS, Stage.AUTHORIZE),
    "verification-failed": (ErrorCode.CREDENTIAL_INVALID, Stage.AUTHORIZE),
    "invalid-payload": (ErrorCode.VALIDATION_FAILED, Stage.VALIDATE),
    "method-unsupported": (ErrorCode.UNSUPPORTED_CAPABILITY, Stage.VALIDATE),
    # the rest of pympp 0.22.0's, by what its errors say each means
    # it didn't take the credential and asks again: with a fresh challenge, pending · payer_action (below)
    "payment-required": (ErrorCode.CREDENTIAL_INVALID, Stage.VALIDATE),
    "bad-request": (ErrorCode.VALIDATION_FAILED, Stage.VALIDATE),
    "no-method-found": (ErrorCode.UNSUPPORTED_CAPABILITY, Stage.VALIDATE),
    # e.g. 3DS. With a fresh challenge to pay, pending · payer_action (PAYER_ACTION below); without one, nothing to do
    "payment-action-required": (ErrorCode.UNSUPPORTED_CAPABILITY, Stage.VALIDATE),
    "payment-outcome-unknown": (ErrorCode.RAIL_UNAVAILABLE, Stage.SETTLE),  # the seller can't tell: settlement_unknown
    # a session's, about its channel
    "session/insufficient-balance": (ErrorCode.INSUFFICIENT_FUNDS, Stage.AUTHORIZE),  # the deposit can't cover it
    "session/amount-exceeds-deposit": (ErrorCode.INSUFFICIENT_FUNDS, Stage.AUTHORIZE),
    "session/invalid-signature": (ErrorCode.CREDENTIAL_INVALID, Stage.AUTHORIZE),
    "session/delta-too-small": (ErrorCode.VALIDATION_FAILED, Stage.VALIDATE),
    "session/channel-not-found": (ErrorCode.CREDENTIAL_EXPIRED, Stage.AUTHORIZE),  # the channel is gone: open another
    "session/channel-finalized": (ErrorCode.CREDENTIAL_EXPIRED, Stage.AUTHORIZE),
}
UNKNOWN_PROBLEM = (ErrorCode.COUNTERPARTY_REJECTED, Stage.AUTHORIZE)  # a problem type with no row (section 10)

# The vocabulary's "402 + fresh Challenge": a paid request answered with a new challenge, for no fault of the
# credential. These problem types, and a 402 with none, are pending (payer_action) until the challenge expires. The
# payer may pay it in a payment of its own.
PAYER_ACTION = frozenset({"payment-required", "payment-action-required"})


def problem_type(problem: dict) -> str | None:
    """A problem's type as PROBLEMS names it: the path after /problems/ (paymentauth.org's), else its last part."""
    t = str(problem.get("type") or "").rstrip("/")
    if not t:
        return None
    return t.split("/problems/", 1)[1] if "/problems/" in t else t.rsplit("/", 1)[-1]


def problem_outcome(problem: dict, fresh: dict | None = None, url: str | None = None) -> Outcome:
    """Map a refusal that carries a problem (a 402, or a session's 410) to its outcome.

    A `PAYER_ACTION` problem (or none) with a fresh challenge that states its expiry is pending (payer_action), with
    the challenge as its action descriptor. Any other problem gets its row in `PROBLEMS`. `fresh` is what
    `fresh_challenge()` read from the 402, and `url` what the payment is for."""
    slug = problem_type(problem) or ""
    if (slug in PAYER_ACTION or not slug) and fresh is not None and fresh.get("expires") is not None:
        return Outcome(
            status=Status.PENDING,
            stage=Stage.AUTHORIZE,
            finality_class=FinalityClass.NONE,
            pending_reason=PendingReason.PAYER_ACTION,
            expires_at=fresh["expires"],
            action_descriptor={"type": "challenge", "url": url, "challengeId": fresh.get("id")},
        )
    code, stage = PROBLEMS.get(slug, UNKNOWN_PROBLEM)
    return Outcome.failed(code, stage, message=problem.get("detail") or None)


def answered(status: int | None, problem: dict, fresh: dict | None = None, url: str | None = None) -> Outcome:
    """Map the answer to a paid request that wasn't paid, in pull mode, to its outcome (vocabulary section 10.2).

    A 402 maps by its problem (`problem_outcome()`). A 403 (credential used up, or refused for good) is
    counterparty_rejected; another 4xx is counterparty_rejected at settle. No usable answer (None, or a 5xx) is
    settlement_unknown, since the request was sent. Push mode's refusals are handled before this is called: they
    are failed with credential_invalid, because the transfer already moved."""
    detail = problem.get("detail") or None
    if status == 402:
        return problem_outcome(problem, fresh, url)
    if status == 403:  # a used-up credential or a policy denial, with no new challenge
        return Outcome.failed(ErrorCode.COUNTERPARTY_REJECTED, Stage.AUTHORIZE, message=detail)
    if status is not None and 400 <= status < 500:
        return Outcome.failed(ErrorCode.COUNTERPARTY_REJECTED, Stage.SETTLE, message=detail)
    return unknown(ErrorCode.RAIL_UNAVAILABLE, Stage.SUBMIT, "sent; no usable reply")


def paid(reference: str, method: str | None, amount: dict) -> Outcome:
    """Map a 200 with a Payment-Receipt to settled, at the offer's amount.

    Reversible for a card method (Stripe's), irreversible otherwise (Tempo, USDC)."""
    final = FinalityClass.REVERSIBLE_WINDOW if method == "stripe" else FinalityClass.IRREVERSIBLE
    if holdable(amount) is None:
        return unknown(ErrorCode.RAIL_UNAVAILABLE, Stage.SETTLE, "paid, but the price can't be read", reference)
    return Outcome.settled(reference, Money(**amount), finality_class=final)


def fresh_challenge(headers: Iterable[str] | None) -> dict | None:
    """Return the first MPP challenge in a 402's WWW-Authenticate headers, or None.

    Read by pympp, as `{"id", "method", "expires"}`. `expires` is a datetime, or None when absent or unreadable."""
    from mpp import Challenge

    for header in headers or ():
        try:
            c = Challenge.from_www_authenticate(header)
        except Exception:  # noqa: S112 (not one pympp reads: the next, if any)
            continue
        try:
            expires = parse_rfc3339(c.expires) if c.expires else None
        except (TypeError, ValueError):
            expires = None
        return {"id": c.id, "method": c.method, "expires": expires}
    return None


def refusal(error: BaseException) -> tuple[ErrorCode, str]:
    """Return the error code and a reason for pympp's refusal before paying.

    Args:
        error: the exception pympp raised.
    """
    name = type(error).__name__
    if name == "NoMethodFoundError":
        # A method for this challenge's method and intent is configured, but its own
        # limits (max_amount, currency, chain, recipient) turned it away at selection.
        offered = {(c.method, c.intent) for c in getattr(error, "challenges", ())}
        configured = {(m.name, m.intent) for m in getattr(error, "methods", ())}
        if offered & configured:
            return ErrorCode.POLICY_DENIED, "outside the method's limits (max_amount, currency, chain or recipient)"
        return ErrorCode.UNSUPPORTED_CAPABILITY, "no configured method pays this challenge"
    if name in ("InvalidChallengeError", "PaymentExpiredError"):
        return ErrorCode.CREDENTIAL_EXPIRED, "the challenge expired"
    if name == "InsufficientFundsError":
        return ErrorCode.INSUFFICIENT_FUNDS, "not enough funds"
    message = str(error)
    for text, code, reason in REFUSALS:
        if text in message:
            return code, reason
    return ErrorCode.VALIDATION_FAILED, "refused by pympp"
