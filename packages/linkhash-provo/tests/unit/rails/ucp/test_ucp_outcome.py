"""A UCP checkout's state in POV's terms (ucp.checkout_outcome), case by case: the whole outcome, what it settled and
where, and the railDetail it writes. The business's reply is read through UCP's SDK (ucp-sdk's models): one it doesn't
read as a checkout, nor as UCP's error, can't say what happened. Each case names the break it catches."""

from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("ucp_sdk", reason="install with: uv run --group rails ...")

from linkhash.provo import Money
from linkhash.provo.rails.ucp import checkout_outcome
from linkhash.provo.spec.outcome import FinalityClass

OK = {"version": "2026-08-25", "status": "success", "payment_handlers": {}}
REFUSED = {"version": "2026-08-25", "status": "error"}
ORDER = {"id": "ord_1", "permalink_url": "https://shop.example/orders/ord_1"}
TOTALS = [{"type": "subtotal", "amount": 1000}, {"type": "total", "amount": 1250}]
LINKS = [{"type": "terms_of_service", "url": "https://shop.example/terms"}]
THREE_DS = "dev.ucp.common.payment.three_ds_challenge"


def checkout(status, **extra):
    """A checkout as UCP's schema has one: what every checkout carries, with status and extra."""
    c = {"ucp": OK, "id": "chk_1", "status": status, "currency": "USD", "line_items": [], "totals": TOTALS}
    return {**c, "links": LINKS, **extra}


def error(code, severity="recoverable", content="no"):
    return {"type": "error", "code": code, "severity": severity, "content": content}


def outcome(c, offer=None, detail=None, **kw):
    detail = {} if detail is None else detail
    o = checkout_outcome(c, offer, detail, **kw)
    return o.to_dict(), o.rail_reference, o.amount_settled, detail


def test_a_completed_checkout_with_its_order_settled_at_its_total():
    """Catches the order's id or URL, the UCP status or the checkout's status left out of railDetail, the total
    misread, or the finality asked for ignored."""
    c = checkout("completed", order=ORDER)
    d, ref, amount, detail = outcome(c)
    assert d == {"status": "settled", "stage": "settle", "finalityClass": "reversible_window"}
    assert (ref, amount) == ("ord_1", Money("12.5", "USD"))
    assert detail == {
        "ucpStatus": "success",
        "sessionStatus": "completed",
        "orderId": "ord_1",
        "orderUrl": "https://shop.example/orders/ord_1",
    }
    assert outcome(c, finality=FinalityClass.IRREVERSIBLE)[0]["finalityClass"] == "irreversible"


@pytest.mark.parametrize(
    "drop, why",
    [("totals", "totals: missing"), ("currency", "currency: missing"), ("links", "links: missing")],
)
def test_a_completed_reply_ucp_s_schema_doesn_t_read_can_t_say_what_it_settled(drop, why):
    """A reply without what UCP's schema requires of a checkout (its total, its currency, its links) isn't one, even
    one saying it's completed with an order: it can't say what it settled, and the outcome says what's missing.
    Catches a reply read as a checkout that UCP's SDK doesn't read as one."""
    c = {k: v for k, v in checkout("completed", order=ORDER).items() if k != drop}
    d, ref, amount, _ = outcome(c, {"amount": {"amount": "12.50", "currency": "USD"}})
    assert (d["status"], d["stage"], d["error"]["code"], ref, amount) == (
        "settlement_unknown",
        "submit",
        "rail_unavailable",
        None,
        None,
    )
    assert d["error"]["message"] == f"the business's reply isn't a UCP checkout ({why})"


def test_completed_without_an_order_may_have_charged():
    d, ref, _, _ = outcome(checkout("completed"))
    assert (d["status"], d["error"]["message"], ref) == (
        "settlement_unknown",
        "completed, but no order was returned",
        None,
    )


@pytest.mark.parametrize("status", ["complete_in_progress", "requires_escalation"])
def test_a_3ds_challenge_is_the_payer_s_step_at_its_url(status):
    """Catches the challenge's URL lost, or the challenge missed."""
    actions = {THREE_DS: [{"id": "c1", "config": {"url": "https://bank.example/3ds"}}, {"id": "c2", "config": {}}]}
    d, *_ = outcome(checkout(status, actions=actions, expires_at="2099-01-01T00:00:00Z"))
    assert d == {
        "status": "pending",
        "stage": "authorize",
        "finalityClass": "none",
        "pendingReason": "payer_action",
        "expiresAt": "2099-01-01T00:00:00.000Z",
        "actionDescriptor": {"type": "3ds", "url": "https://bank.example/3ds"},
    }


def test_an_escalation_sends_the_payer_to_continue_url_with_the_business_s_words():
    """Catches the continue URL lost, or the escalation's message left out of railDetail."""
    msg = error("requires_buyer_input", severity="requires_buyer_input", content="Sign in")
    c = checkout("requires_escalation", continue_url="https://shop.example/c/1", messages=[msg])
    d, _, _, detail = outcome(c)
    assert (d["pendingReason"], d["actionDescriptor"]) == (
        "payer_action",
        {"type": "escalation", "url": "https://shop.example/c/1"},
    )
    assert detail["messageCode"] == "requires_buyer_input" and detail["messageSeverity"] == "requires_buyer_input"
    assert detail["messageText"] == "Sign in"


def test_a_checkout_in_progress_waits_on_the_business_for_an_hour_unless_it_says():
    """Catches the business's wait read as the payer's, or the default wait gone or counted back."""
    d, *_ = outcome(checkout("complete_in_progress", expires_at="2099-01-01T00:00:00Z"))
    assert (d["pendingReason"], d.get("actionDescriptor"), d["expiresAt"]) == (
        "counterparty",
        None,
        "2099-01-01T00:00:00.000Z",
    )
    before = datetime.now(UTC)
    o = checkout_outcome(checkout("complete_in_progress"), None, {})
    assert o.expires_at is not None
    assert before + timedelta(hours=1) <= o.expires_at <= datetime.now(UTC) + timedelta(hours=1)


def test_a_canceled_checkout_failed_and_a_status_ucp_doesn_t_declare_may_have_charged():
    """Catches a canceled checkout read as unknown, or a status UCP's SDK doesn't declare read as one: such a reply
    isn't a UCP checkout, and can't say whether an order was placed."""
    d, *_ = outcome(checkout("canceled"))
    assert (d["status"], d["error"]["code"], d["stage"], d["error"]["message"]) == (
        "failed",
        "counterparty_rejected",
        "authorize",
        "the checkout was canceled",
    )
    d, *_ = outcome(checkout("shipped"))
    assert (d["status"], d["error"]["code"]) == ("settlement_unknown", "rail_unavailable")
    assert d["error"]["message"] == "the business's reply isn't a UCP checkout (status: literal_error)"


@pytest.mark.parametrize(
    "code, error_code, stage",
    [
        ("payment_failed", "counterparty_rejected", "authorize"),
        ("out_of_stock", "counterparty_rejected", "authorize"),
        ("item_unavailable", "counterparty_rejected", "authorize"),
        ("address_undeliverable", "validation_failed", "validate"),
        ("eligibility_invalid", "validation_failed", "validate"),
        ("something_new", "validation_failed", "validate"),
    ],
)
def test_the_first_error_message_says_why_no_order_was_placed(code, error_code, stage):
    """Catches a warning read as the reason, a code read as another, or the message's words kept whole."""
    messages = [
        {"type": "warning", "code": "payment_failed", "content": "a warning"},
        error(code, content="x" * 300),
        error("out_of_stock"),
    ]
    d, _, _, detail = outcome(checkout("ready_for_complete", messages=messages))
    assert (d["status"], d["error"]["code"], d["stage"], d["error"]["message"]) == ("failed", error_code, stage, code)
    assert detail == {
        "ucpStatus": "success",
        "sessionStatus": "ready_for_complete",
        "messageCode": code,
        "messageSeverity": "recoverable",
        "messageText": "x" * 256,
    }


def test_a_checkout_left_without_an_error_says_its_status():
    d, *_ = outcome(checkout("incomplete"))
    assert (d["status"], d["error"]["code"], d["error"]["message"]) == (
        "failed",
        "validation_failed",
        "not completed (status incomplete)",
    )


@pytest.mark.parametrize(
    "limit, code",
    [
        ({"tokenMaxMinor": 1000, "tokenCurrency": "usd"}, "limit_exceeded"),  # over it, case aside
        ({"tokenMaxMinor": 1250, "tokenCurrency": "usd"}, "counterparty_rejected"),  # exactly at it
        ({"tokenMaxMinor": 1000, "tokenCurrency": "eur"}, "counterparty_rejected"),
        ({"tokenMaxMinor": "1000", "tokenCurrency": "usd"}, "counterparty_rejected"),
        ({}, "counterparty_rejected"),
    ],
)
def test_a_failed_payment_over_the_token_s_limit_is_the_agent_s_own_limit(limit, code):
    d, *_ = outcome(checkout("ready_for_complete", messages=[error("payment_failed")]), detail=dict(limit))
    assert d["error"]["code"] == code
    if code == "limit_exceeded":
        assert d["stage"] == "authorize" and d["error"]["message"] == (
            "payment_failed: the total (1250) is over the payment token's limit (1000), in minor units"
        )


def test_a_reply_that_isn_t_a_checkout_is_a_refusal_or_can_t_be_told():
    """UCP's error response (no checkout, and why) is a refusal; a reply UCP's SDK reads as neither a checkout nor
    an error response can't be told, and says why. Catches an error reply read as a checkout, its code lost, or a
    reply that's neither read as failed."""
    d, _, _, detail = outcome({"ucp": REFUSED, "messages": [error("out_of_stock")]})
    assert (d["status"], d["error"]["code"], d["stage"], d["error"]["message"]) == (
        "failed",
        "counterparty_rejected",
        "authorize",
        "out_of_stock",
    )
    assert detail["ucpStatus"] == "error" and detail["messageCode"] == "out_of_stock"
    d, *_ = outcome({"ucp": REFUSED, "messages": [{"type": "info", "content": "try later"}]})  # says no error
    assert (d["error"]["code"], d["stage"], d["error"]["message"]) == (
        "validation_failed",
        "validate",
        "the business returned no checkout",
    )
    d, *_ = outcome({"ucp": {"status": "error"}})  # UCP's error response names its version, and at least a message
    assert d["status"] == "settlement_unknown" and d["error"]["message"].startswith("the business's reply isn't a UCP")
    d, *_ = outcome({"ucp": OK, "status": "completed"})  # no id: not a checkout, and no refusal either
    assert (d["status"], d["error"]["message"]) == (
        "settlement_unknown",
        "the business's reply isn't a UCP checkout (id: missing; line_items: missing; currency: missing; and 2 more)",
    )


def test_an_error_message_without_words_records_none():
    d, _, _, detail = outcome(checkout("incomplete", messages=[error("out_of_stock", content="")]))
    assert detail["messageText"] == "" and d["error"]["code"] == "counterparty_rejected"


def test_an_error_reply_shaped_like_a_checkout_is_still_a_refusal():
    """Catches UCP's error status ignored when the body is also a checkout, completed with an order."""
    refused = checkout("completed", ucp={**OK, "status": "error"}, order=ORDER, messages=[error("out_of_stock")])
    d, *_ = outcome(refused)
    assert (d["status"], d["error"]["code"]) == ("failed", "counterparty_rejected")
