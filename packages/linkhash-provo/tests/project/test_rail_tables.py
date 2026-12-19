"""The rails' own wording tables, read against the specs and SDKs they follow: the statuses ACP and UCP define, and
the refusals pympp and the x402 SDK word. Project tests, so they read the rails' private tables, as the SDK checker
does."""

import pytest

from linkhash.provo.rails.x402._outcome import sdk_refusal_code

# ACP's spec, 2026-04-17 (spec/2026-04-17/openapi/openapi.agentic_checkout.yaml): CheckoutSessionBase.status and
# MessageError.code, word for word
ACP_STATUSES = {
    "incomplete", "not_ready_for_payment", "requires_escalation", "authentication_required", "ready_for_payment",
    "pending_approval", "complete_in_progress", "completed", "canceled", "in_progress", "expired",
}  # fmt: skip


ACP_MESSAGE_CODES = {
    "missing", "invalid", "out_of_stock", "payment_declined", "requires_sign_in", "requires_3ds", "low_stock",
    "quantity_exceeded", "coupon_invalid", "coupon_expired", "minimum_not_met", "maximum_exceeded",
    "region_restricted", "age_verification_required", "approval_required", "unsupported", "not_found", "conflict",
    "rate_limited", "expired", "intervention_required",
}  # fmt: skip


def test_every_status_acp_defines_is_read_and_none_other():
    """ACP has no SDK to check: its statuses and codes are checked against its spec here."""
    from linkhash.provo.rails.acp._common import MESSAGE_CODES, NOT_PLACED, PENDING

    assert set(PENDING) | NOT_PLACED | {"completed", "canceled", "expired"} == ACP_STATUSES
    assert set(MESSAGE_CODES) <= ACP_MESSAGE_CODES


# UCP's spec, 2026-08-25 (ucp.dev/2026-08-25/specification/shopping/checkout): its checkout statuses, word for word
UCP_STATUSES = {
    "incomplete", "requires_escalation", "ready_for_complete", "complete_in_progress", "completed", "canceled",
}  # fmt: skip


def test_every_status_ucp_defines_is_read_and_none_other():
    """UCP has no SDK to check: its statuses are checked against its spec here."""
    from linkhash.provo.rails.ucp._common import NOT_PLACED

    assert NOT_PLACED | {"requires_escalation", "complete_in_progress", "completed", "canceled"} == UCP_STATUSES


@pytest.mark.parametrize(
    "said, code, reason",
    [  # word for word as pympp 0.22.0's clients raise them (provo-sdk-check checks each wording is still there)
        ("Tempo charge amount exceeds max_amount.", "policy_denied", "over the method's max_amount"),
        ("Tempo charge amount exceeds max_atomic_amount.", "policy_denied", "over the method's max_amount"),
        ("Chain ID not allowed: 1", "policy_denied", "outside the method's allowed chains, currencies or origins"),
        (
            "EVM currency is not allowed: 0x20c0",
            "policy_denied",
            "outside the method's allowed chains, currencies or origins",
        ),
        (
            "Payment origin is not allowed",
            "policy_denied",
            "outside the method's allowed chains, currencies or origins",
        ),
        (
            "Challenge requests recipient 0xab, which is not in the client's expected recipients",
            "policy_denied",
            "a recipient the method doesn't expect",
        ),
        (
            "Challenge requests chain ID 1, but client is restricted to 4217",
            "policy_denied",
            "a chain the method isn't restricted to",
        ),
        (
            "Challenge requests currency 0xab, which is not a currency the client pinned for its amount caps",
            "policy_denied",
            "a currency the method's caps aren't pinned to",
        ),
        ("EVM client does not sign zero-amount charges", "policy_denied", "a zero-amount offer"),
        ("requested voucher amount 5 exceeds local maxDeposit 4", "policy_denied", "over the session's max_deposit"),
        ("opening deposit 10 below request amount 20", "policy_denied", "the session's max_deposit is below the price"),
        (
            "Zero-amount Tempo realm a.example differs from request host b.example; configure trusted_tempo_realms "
            "for a known server origin",
            "policy_denied",
            "a realm the method doesn't trust",
        ),
        ("RPC gas-price quote exceeds payer fee policy", "policy_denied", "a fee over the payer's fee policy"),
        ("Transaction exceeds payer total-fee budget", "policy_denied", "over the payer's total-fee budget"),
        ("Unexpected session recipient: 0xab", "policy_denied", "a session recipient the method doesn't expect"),
        ("No account configured for signing", "rail_not_configured", "the method has no account to sign with"),
        ("No account configured for EVM credentials", "rail_not_configured", "the method has no account to sign with"),
        ("No create_token callback configured", "rail_not_configured", "the method has no token callback"),
        (
            "Charges require a funded fee token for transaction fees",
            "insufficient_funds",
            "no funds for the transaction's fees",
        ),
        (
            "Session deposit cannot cover the next voucher and no request is available to top it up.",
            "insufficient_funds",
            "the session's deposit can't cover it",
        ),
        (
            "Challenge does not support push mode.",
            "unsupported_capability",
            "a payment mode or split the method can't do",
        ),
        ("EVM charges do not support splits", "unsupported_capability", "a payment split the method can't do"),
        (
            "Challenge supportedModes names no known mode.",
            "unsupported_capability",
            "a payment mode the method can't do",
        ),
        (
            "EVM authorization is not accepted by this challenge",
            "unsupported_capability",
            "a signature the challenge won't take",
        ),
        ("Unsupported intent: subscription", "unsupported_capability", "an intent the method can't pay"),
        (
            "x402 exact permit2 signing is not implemented",
            "unsupported_capability",
            "a signing method the method can't do",
        ),
        (
            "Channel 0xab cannot be reused (closed or not found on-chain).",
            "credential_expired",
            "the channel can't be used again: open another",
        ),
        (
            "Sponsored challenge expires in less than 30 seconds; request a new challenge",
            "credential_expired",
            "the challenge expires too soon: ask for a new one",
        ),
        ("tempo session challenge missing recipient", "validation_failed", "refused by pympp"),
        (
            "SessionManager: a request is already in flight; concurrent requests on one manager are not supported",
            "validation_failed",
            "refused by pympp",
        ),
    ],
)
def test_each_refusal_pympp_words_gets_its_pov_code(said, code, reason):
    """Catches a wording read as another refusal, or the reason the receipt gives for it changed."""
    pytest.importorskip("mpp", reason="install with: uv run --group rails ...")
    from linkhash.provo.rails.mpp._outcome import refusal

    got = refusal(ValueError(said))
    assert (got[0].value, got[1]) == (code, reason)


def test_pympp_s_own_refusal_classes_get_their_pov_codes():
    """Catches an error class pympp raises read by the wrong name, NoMethodFoundError's two cases told apart
    wrongly (a method for the offer turned it away: the payer's policy; none for it: unsupported), or their reasons
    changed. Built with pympp's own classes."""
    pytest.importorskip("mpp", reason="install with: uv run --group rails ...")
    from types import SimpleNamespace

    from mpp.errors import InvalidChallengeError, NoMethodFoundError, PaymentExpiredError
    from mpp.methods.tempo.client import InsufficientFundsError

    from linkhash.provo.rails.mpp._outcome import refusal

    tempo = SimpleNamespace(method="tempo", intent="charge")
    ours = SimpleNamespace(name="tempo", intent="charge")
    other = SimpleNamespace(name="stripe", intent="charge")
    cases = [
        (
            NoMethodFoundError([tempo], [ours]),
            "policy_denied",
            "outside the method's limits (max_amount, currency, chain or recipient)",
        ),
        (NoMethodFoundError([tempo], [other]), "unsupported_capability", "no configured method pays this challenge"),
        (NoMethodFoundError(), "unsupported_capability", "no configured method pays this challenge"),
        (InvalidChallengeError("c1"), "credential_expired", "the challenge expired"),
        (PaymentExpiredError("2026-01-01"), "credential_expired", "the challenge expired"),
        (InsufficientFundsError("not enough"), "insufficient_funds", "not enough funds"),
        (ValueError("something pympp never said"), "validation_failed", "refused by pympp"),
    ]
    assert [(refusal(e)[0].value, refusal(e)[1]) for e, *_ in cases] == [(c, r) for _, c, r in cases]


def test_unknown_sdk_refusal_wording_is_validation_failed():
    assert sdk_refusal_code("something new").value == "validation_failed"
