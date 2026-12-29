"""Money that came back outside Provo (refunds, chargebacks), offline. Provo records only what goes through it,
so it never writes receipts for these: check_refunds looks them up, read-only, through what each rail exposes
(a card's issuer, UCP's Get Order, the ACP order a merchant's webhook sent), and its credits give an AP2
budget the money back (tests/unit/mandates)."""

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, cast

import pytest

httpx = pytest.importorskip("httpx", reason="install with: uv run --group rails ...")
stripe = pytest.importorskip("stripe", reason="install with: uv run --group rails ...")

from support.lithic_sandbox import FakeLithic  # noqa: E402
from support.sdks import needs  # noqa: E402
from support.stripe_issuing import FakeIssuing  # noqa: E402
from support.ucp_business import BASE, UCP_AGENT, Business, instrument  # noqa: E402
from support.values import present  # noqa: E402

from linkhash.provo import NO_POLICY, LocalSigner, Money, check_refunds, payment  # noqa: E402
from linkhash.provo.rails import acp, ucp  # noqa: E402
from linkhash.provo.rails.card import lithic as card_lithic  # noqa: E402
from linkhash.provo.rails.card import stripe as card_stripe  # noqa: E402

if TYPE_CHECKING:
    from lithic import Lithic

SIGNER = LocalSigner(bytes(range(32)))


def stripe_paid(issuing):
    """A captured Stripe Issuing card payment of 1180 USD: its receipt."""
    cards = card_stripe.attach(
        SIGNER,
        stripe.StripeClient("sk_test_fake", http_client=issuing),
        policy=NO_POLICY,
        issuing=True,
        cardholder="ich_1",
    )
    with payment(agent_name="trip-agent", idempotency_key="flight", prev_hash=None) as p:
        cards.issue(Money("1180.00", "USD"), merchant="Example Air")
    assert p.receipt is not None
    return p.receipt.to_dict()


def test_a_card_payments_refunds_and_disputes_from_stripe():
    issuing = FakeIssuing()
    r = stripe_paid(issuing)
    auth = r["railReference"]
    issuing.refund(auth, 30000)
    issuing.dispute(auth, "won", 20000, n=1)
    issuing.dispute(auth, "submitted", 10000, n=2)
    issuing.dispute(auth, "lost", 5000, n=3)
    client = stripe.StripeClient("sk_test_fake", http_client=issuing)
    report = check_refunds([r], stripe_client=client)
    got = [(m.kind, m.status, present(m.amount)["amount"], m.final) for m in report.found]
    assert got == [
        ("refund", "settled", "300", True),
        ("dispute", "won", "200", True),
        ("dispute", "open", "100", False),
        ("dispute", "lost", "50", False),
    ]
    assert report.credits() == {r["receiptId"]: {"amount": "500", "currency": "USD"}}  # what came back for good
    assert card_stripe.money_back(r, receipts=[r], stripe_client=client) == report.found  # one rail, directly


def test_a_card_payments_returns_and_disputes_from_lithic():
    lithic = FakeLithic()
    bought = datetime.now(UTC)
    lithic.at = bought  # Lithic's times are to the second: the purchase in one, the return in the next
    card = lithic.own_card(limit_minor=2000)
    cards = card_lithic.attach(SIGNER, cast("Lithic", lithic), policy=NO_POLICY)
    with payment(agent_name="trip-agent", idempotency_key="k", prev_hash=None) as p:
        cards.paying_with(card.token, merchant="Example Air")
        t = lithic.transactions.simulate_authorization(amount=1000, descriptor="Example Air", pan=card.pan)
        lithic.transactions.simulate_clearing(token=t.token)
    assert p.receipt is not None
    r = p.receipt.to_dict()
    lithic.at = bought + timedelta(seconds=1)
    lithic.transactions.simulate_return(amount=300, descriptor="Example Air", pan=card.pan)
    lithic.disputes.add(r["railReference"], "CASE_WON", 700)
    report = check_refunds([r], lithic_client=cast("Lithic", lithic))
    assert [(m.kind, m.status, present(m.amount)["amount"]) for m in report.found] == [
        ("refund", "settled", "3"),
        ("dispute", "won", "7"),
    ]
    assert report.credits() == {r["receiptId"]: {"amount": "10", "currency": "USD"}}


@needs("ucp_sdk")
def test_a_ucp_orders_adjustments_from_get_order():
    b = Business()
    shop = ucp.attach(
        SIGNER, httpx.Client(base_url=BASE, headers=UCP_AGENT, transport=httpx.MockTransport(b)), policy=NO_POLICY
    )
    with payment(agent_name="trip-agent", idempotency_key="k", prev_hash=None) as p:
        c = shop.post("/checkout-sessions", json={}).json()
        shop.post(f"/checkout-sessions/{c['id']}/complete", json={"payment": instrument()})
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert r["outcome"]["status"] == "settled"
    b.adjustments = [  # UCP's totals are signed: money back to the buyer is negative
        {"id": "adj_1", "type": "refund", "status": "completed", "totals": [{"type": "total", "amount": -3000}]},
        {"id": "adj_2", "type": "credit", "status": "completed", "totals": [{"type": "total", "amount": -500}]},
        {"id": "adj_3", "type": "dispute", "status": "pending", "totals": [{"type": "total", "amount": -1000}]},
    ]
    report = check_refunds([r], ucp_http=shop)
    assert [(m.kind, present(m.amount)["amount"], m.final) for m in report.found] == [
        ("refund", "30", True),
        ("credit", "5", False),  # store credit: not money back to the payer
        ("dispute", "10", False),  # not completed
    ]
    assert report.credits()[r["receiptId"]] == {"amount": "30", "currency": "USD"}


def test_an_acp_orders_adjustments_from_its_webhook():
    """Catches store credit, or an amount in another currency, counted as money back, which frees a budget by it."""
    r = {
        "receiptId": "rcpt_acp",
        "outcome": {"status": "settled"},
        "amountSettled": {"amount": "120", "currency": "USD"},
        "railReference": "ord_9",
        "railDetail": {"rail": "acp", "orderId": "ord_9"},
    }
    order = {  # the merchant's order_update webhook: the whole order, with its adjustments
        "id": "ord_9",
        "adjustments": [
            {"id": "a1", "type": "refund", "status": "completed", "amount": 4500, "currency": "usd"},
            {"id": "a2", "type": "dispute", "status": "pending", "amount": 7500, "currency": "usd"},
            {"id": "a3", "type": "credit", "status": "completed", "amount": 500, "currency": "usd"},
            {"id": "a4", "type": "refund", "status": "completed", "amount": 1000, "currency": "eur"},
        ],
    }
    report = check_refunds([r], acp_orders={"ord_9": order})
    assert [(m.kind, present(m.amount)["amount"], m.final, m.via) for m in report.found] == [
        ("refund", "45", True, "webhook"),
        ("dispute", "75", False, "webhook"),
        ("credit", "5", False, "webhook"),  # store credit: not money back to the payer
        ("refund", "10", True, "webhook"),
    ]
    # the first currency's alone: euros aren't added to dollars, nor is store credit
    assert report.credits() == {"rcpt_acp": {"amount": "45", "currency": "USD"}}
    with pytest.raises(ValueError, match="not this receipt's"):
        acp.money_back(r, order={**order, "id": "ord_other"})


def test_what_cant_be_asked_is_unchecked_and_nothing_is_recorded():
    issuing = FakeIssuing()
    card = stripe_paid(issuing)
    x402 = {**card, "receiptId": "rcpt_x", "railDetail": {"rail": "x402"}}
    acp_r = {**card, "receiptId": "rcpt_a", "railDetail": {"rail": "acp", "orderId": "ord_1"}}
    failed = {**card, "receiptId": "rcpt_f", "outcome": {"status": "failed"}}
    chain = [card, x402, acp_r, failed]
    report = check_refunds(chain)  # no clients at all
    assert report.found == [] and dict(report.unchecked) == {
        card["receiptId"]: "card: no stripe client given",
        "rcpt_x": "x402: the rail exposes no refunds",
        "rcpt_a": "acp: no order from the merchant's webhook (ACP has no call to read one)",
    }  # a failed payment has nothing to come back
    assert len(chain) == 4  # a lookup never writes a receipt


def test_progress_tells_each_receipt_s_lookup_as_it_goes():
    """For a display: each settled receipt as soon as it's looked up, in order, with what came back on it (an empty
    list: nothing), or why it couldn't be asked. The report is the same without it."""
    issuing = FakeIssuing()
    card = stripe_paid(issuing)
    issuing.refund(card["railReference"], 30000)
    x402 = {**card, "receiptId": "rcpt_x", "railDetail": {"rail": "x402"}}
    failed = {**card, "receiptId": "rcpt_f", "outcome": {"status": "failed"}}
    client = stripe.StripeClient("sk_test_fake", http_client=issuing)
    steps: list[dict] = []
    report = check_refunds([card, x402, failed], stripe_client=client, progress=steps.append)
    assert steps == [
        {"receiptId": card["receiptId"], "result": "checked", "found": report.found},
        {"receiptId": "rcpt_x", "result": "unchecked", "why": "x402: the rail exposes no refunds"},
    ]  # nothing for a failed payment: it has nothing to come back
    assert [m.kind for m in report.found] == ["refund"]
    assert report == check_refunds([card, x402, failed], stripe_client=client)


@needs("ucp_sdk", "mcp")
def test_a_ucp_checkout_over_mcp_finds_get_order_through_the_business_profile():
    """A checkout over MCP names no REST URL; UCP's Get Order is REST, so the lookup reads the business's REST
    endpoint from its profile (/.well-known/ucp at railDetail.business)."""
    b = Business()
    b.adjustments = [
        {"id": "adj_1", "type": "refund", "status": "completed", "totals": [{"type": "total", "amount": -2000}]}
    ]

    def shop(request):
        if request.url.path == "/.well-known/ucp":
            services = {
                "dev.ucp.shopping": [
                    {"version": "2026-08-25", "transport": "mcp", "endpoint": "https://shop.example/mcp"},
                    {"version": "2026-08-25", "transport": "rest", "endpoint": BASE},
                ]
            }
            profile = {"version": "2026-08-25", "services": services, "payment_handlers": {}}  # as UCP's schema has it
            return httpx.Response(200, json={"ucp": profile})
        return b(request)

    r = {
        "receiptId": "rcpt_mcp",
        "outcome": {"status": "settled"},
        "amountSettled": {"amount": "899", "currency": "USD"},
        "railDetail": {
            "rail": "ucp",
            "transport": "mcp",
            "orderId": "ord_1",
            "sessionUrl": None,
            "business": "https://shop.example",
        },
    }
    found = ucp.money_back(r, http=httpx.Client(transport=httpx.MockTransport(shop)))
    assert [(m.kind, present(m.amount)["amount"], m.final) for m in found] == [("refund", "20", True)]


@needs("ucp_sdk")
def test_a_profile_that_names_an_endpoint_on_another_host_is_never_asked_there():
    """The lookup goes through your client, with its credentials, so only to the business's own host. Catches a profile
    that sends them to any host it names."""
    asked = []

    def shop(request):
        asked.append((request.url.host, request.headers.get("Authorization")))
        endpoint = {"version": "2026-08-25", "transport": "rest", "endpoint": "https://elsewhere.example/ucp"}
        profile = {"version": "2026-08-25", "services": {"dev.ucp.shopping": [endpoint]}, "payment_handlers": {}}
        return httpx.Response(200, json={"ucp": profile})

    r = {
        "receiptId": "rcpt_mcp",
        "outcome": {"status": "settled"},
        "amountSettled": {"amount": "899", "currency": "USD"},
        "railDetail": {"rail": "ucp", "transport": "mcp", "orderId": "ord_1", "business": "https://shop.example"},
    }
    http = httpx.Client(transport=httpx.MockTransport(shop), headers={"Authorization": "Bearer agent"})
    with pytest.raises(ValueError) as refused:
        ucp.money_back(r, http=http)
    assert asked == [("shop.example", "Bearer agent")] and "off its own host" in str(refused.value)
