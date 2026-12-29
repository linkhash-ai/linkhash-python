"""An ACP checkout session's state in POV's terms (acp.session_outcome), case by case: the whole outcome, what it
settled and where, and the railDetail it writes. Each case names the break it catches."""

from datetime import UTC, datetime, timedelta

import pytest

from linkhash.provo import Money
from linkhash.provo.rails.acp import session_outcome

ORDER = {"id": "ord_1", "status": "confirmed"}
TOTALS = [{"type": "subtotal", "amount": 1000}, {"type": "total", "amount": 1250}]


def outcome(session, offer=None, detail=None):
    detail = {} if detail is None else detail
    o = session_outcome(session, offer, detail)
    return o.to_dict(), o.rail_reference, o.amount_settled, detail


def test_a_completed_session_with_its_order_settled_at_its_total():
    """Catches the order's id, its status or the session's status left out of railDetail, or the total misread."""
    d, ref, amount, detail = outcome({"status": "completed", "order": ORDER, "currency": "usd", "totals": TOTALS})
    assert d == {"status": "settled", "stage": "settle", "finalityClass": "reversible_window"}
    assert (ref, amount) == ("ord_1", Money("12.5", "USD"))
    assert detail == {"sessionStatus": "completed", "orderId": "ord_1", "orderStatus": "confirmed"}


def test_a_completed_session_without_a_total_settles_at_the_offer_or_stays_open():
    """Catches the offer's amount ignored, and a completed order with no amount at all read as settled."""
    session = {"status": "completed", "order": ORDER}
    offer = {"amount": {"amount": "12.50", "currency": "USD"}}
    assert outcome(session, offer)[1:3] == ("ord_1", Money("12.50", "USD"))
    d, ref, amount, _ = outcome(session)
    assert d["status"] == "settlement_unknown" and (ref, amount) == ("ord_1", None)
    assert d["error"]["code"] == "rail_unavailable" and d["error"]["message"] == "completed, but no total was given"
    assert d["stage"] == "submit"


def test_completed_without_an_order_may_have_charged():
    d, ref, _, detail = outcome({"status": "completed", "order": {"status": "x"}})
    assert (d["status"], d["error"]["code"], ref) == ("settlement_unknown", "rail_unavailable", None)
    assert d["error"]["message"] == "completed, but no order was returned" and detail == {"sessionStatus": "completed"}


@pytest.mark.parametrize(
    "status, reason, action",
    [
        ("authentication_required", "payer_action", "3ds"),
        ("requires_escalation", "payer_action", "escalation"),
        ("complete_in_progress", "counterparty", None),
        ("in_progress", "counterparty", None),
        ("pending_approval", "counterparty", None),  # the merchant's person, or the buyer's: not a policy that asked
    ],
)
def test_each_pending_status_says_what_it_waits_for(status, reason, action):
    """Catches a pending status read as another, the payer's step without its URL (the first link that has one), or
    a waiting session given a descriptor."""
    links = [{"type": "terms"}, "junk", {"type": "continue", "url": "https://shop.example/3ds"}]
    d, *_ = outcome({"status": status, "links": links, "expires_at": "2099-01-01T00:00:00Z"})
    expected = {
        "status": "pending",
        "stage": "authorize",
        "finalityClass": "none",
        "pendingReason": reason,
        "expiresAt": "2099-01-01T00:00:00.000Z",
    }
    if action:
        expected["actionDescriptor"] = {"type": action, "url": "https://shop.example/3ds"}
    assert d == expected


def test_a_pending_session_that_names_no_expiry_waits_an_hour():
    """Catches the default wait gone, or counted back from now."""
    before = datetime.now(UTC)
    o = session_outcome({"status": "in_progress", "expires_at": "not a time"}, None, {})
    assert o.expires_at is not None
    assert before + timedelta(hours=1) <= o.expires_at <= datetime.now(UTC) + timedelta(hours=1)


@pytest.mark.parametrize(
    "status, code, stage, message",
    [
        ("canceled", "counterparty_rejected", "authorize", "the merchant canceled the checkout"),
        ("expired", "credential_expired", "validate", "the checkout session expired"),
    ],
)
def test_a_canceled_or_expired_session_failed(status, code, stage, message):
    d, *_ = outcome({"status": status})
    assert (d["status"], d["error"]["code"], d["stage"], d["error"]["message"]) == ("failed", code, stage, message)


def test_a_status_acp_doesn_t_define_may_have_charged():
    d, *_ = outcome({"status": "shipped"})
    assert (d["status"], d["error"]["code"]) == ("settlement_unknown", "rail_unavailable")
    assert d["error"]["message"] == "a session status ACP doesn't define (shipped): it may have charged"


@pytest.mark.parametrize(
    "code, error, stage",
    [
        ("payment_declined", "counterparty_rejected", "authorize"),
        ("expired", "credential_expired", "validate"),
        ("out_of_stock", "counterparty_rejected", "authorize"),
        ("maximum_exceeded", "limit_exceeded", "authorize"),
        ("rate_limited", "rail_unavailable", "validate"),
        ("something_new", "validation_failed", "validate"),  # a code ACP doesn't list: the default
    ],
)
def test_the_first_error_message_says_why_no_order_was_placed(code, error, stage):
    """Catches an info message read as the reason, the message's code or words left out of railDetail, its words
    kept whole, or a code read as another."""
    messages = [
        "junk",
        {"type": "info", "code": "payment_declined", "content": "ignore me"},
        {"type": "error", "code": code, "content": "x" * 300},
        {"type": "error", "code": "rate_limited", "content": "a second error"},
    ]
    d, _, _, detail = outcome({"status": "ready_for_payment", "messages": messages})
    assert (d["status"], d["error"]["code"], d["stage"], d["error"]["message"]) == ("failed", error, stage, code)
    assert detail == {"sessionStatus": "ready_for_payment", "messageCode": code, "messageText": "x" * 256}


def test_a_message_asking_for_3ds_is_the_payer_s_step():
    d, *_ = outcome({"status": "incomplete", "messages": [{"type": "error", "code": "requires_3ds"}]})
    assert (d["status"], d["pendingReason"], d["actionDescriptor"]) == (
        "pending",
        "payer_action",
        {"type": "3ds", "url": None},
    )


@pytest.mark.parametrize(
    "allowance, currency, code",
    [
        ({"allowanceMaxMinor": 1000, "allowanceCurrency": "USD"}, "usd", "limit_exceeded"),  # over it, case aside
        ({"allowanceMaxMinor": 1250, "allowanceCurrency": "usd"}, "usd", "counterparty_rejected"),  # exactly at it
        ({"allowanceMaxMinor": 1000, "allowanceCurrency": "eur"}, "usd", "counterparty_rejected"),  # another currency
        ({"allowanceMaxMinor": "1000", "allowanceCurrency": "usd"}, "usd", "counterparty_rejected"),  # not a number
        ({}, "usd", "counterparty_rejected"),  # no allowance seen
    ],
)
def test_a_decline_over_the_delegated_allowance_is_the_agent_s_own_limit(allowance, currency, code):
    """Catches the comparison off by one, the currencies not compared (or compared with case), or a decline under
    the allowance read as the agent's limit."""
    session = {
        "status": "ready_for_payment",
        "currency": currency,
        "totals": TOTALS,
        "messages": [{"type": "error", "code": "payment_declined"}],
    }
    d, *_ = outcome(session, detail=dict(allowance))
    assert d["error"]["code"] == code
    if code == "limit_exceeded":
        assert d["stage"] == "authorize" and d["error"]["message"] == (
            "payment_declined: the total (1250) is over the delegated allowance (1000), in minor units"
        )


def test_a_session_left_without_an_error_says_its_status():
    d, *_ = outcome({"status": "not_ready_for_payment", "messages": [{"type": "info", "code": "x"}]})
    assert (d["status"], d["error"]["code"], d["stage"]) == ("failed", "validation_failed", "validate")
    assert d["error"]["message"] == "not completed (status not_ready_for_payment)"


def test_an_error_message_without_words_records_none():
    d, _, _, detail = outcome({"status": "incomplete", "messages": [{"type": "error", "code": "out_of_stock"}]})
    assert detail["messageText"] == "" and d["error"]["code"] == "counterparty_rejected"


def test_an_allowance_and_a_session_that_both_name_no_currency_are_compared():
    """Catches a missing currency read as a different one."""
    session = {
        "status": "ready_for_payment",
        "totals": TOTALS,
        "messages": [{"type": "error", "code": "payment_declined"}],
    }
    assert outcome(session, detail={"allowanceMaxMinor": 1000})[0]["error"]["code"] == "limit_exceeded"
