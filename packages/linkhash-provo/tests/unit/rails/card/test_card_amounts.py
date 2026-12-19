"""The card's amounts: its limit never exceeds max_money (and is never 0, which an issuer
reads as no limit), a read-only attach never writes the card, and the receipt counts every
authorization the block made, not just the last one. Offline: Stripe through stripe-python's
own HTTP hook, Lithic in memory."""

from typing import TYPE_CHECKING, cast

import pytest

stripe = pytest.importorskip("stripe", reason="install with: uv run --group rails ...")

from support.lithic_sandbox import FakeLithic  # noqa: E402
from support.stripe_issuing import FakeIssuing  # noqa: E402
from support.values import present  # noqa: E402

from linkhash.provo import NO_POLICY, LocalSigner, Money, payment, verify  # noqa: E402
from linkhash.provo.rails.card import CardChecks  # noqa: E402
from linkhash.provo.rails.card import lithic as lithic_card  # noqa: E402
from linkhash.provo.rails.card import stripe as stripe_card  # noqa: E402

if TYPE_CHECKING:
    from lithic import Lithic

S = LocalSigner(bytes(range(32)))


def stripe_cards(cardholder: str | None = "ich_test1", policy=NO_POLICY):
    issuing = FakeIssuing()
    return issuing, stripe_card.attach(
        S,
        stripe.StripeClient("sk_test_fake", http_client=issuing),
        policy=policy,
        issuing=cardholder is not None,
        cardholder=cardholder,
    )


@pytest.mark.parametrize("amount, limit", [("10.015", 1001), ("10.0099", 1000)])  # not half up, not to nearest
def test_a_card_s_limit_is_rounded_down_never_above_max_money(amount, limit):
    issuing, cards = stripe_cards()
    with payment(agent_name="a", idempotency_key="k", prev_hash=None):
        c = cards.issue(Money(amount, "USD"), merchant="Example Air")
    assert issuing.cards[c.id]["limit"] == limit


@pytest.mark.parametrize("amount", ["0.004", "0"])
def test_max_money_below_one_cent_issues_no_card(amount):
    """0 is no limit at all, on Lithic: a card for less than one cent isn't issued."""
    fake = FakeLithic()
    cards = lithic_card.attach(S, cast("Lithic", fake), policy=NO_POLICY, issuing=True)
    with payment(agent_name="a", idempotency_key="k", prev_hash=None), pytest.raises(ValueError, match="minor unit"):
        cards.issue(Money(amount, "USD"), merchant="Example Air")
    assert fake.writes == 0


def test_a_read_only_attach_never_writes_the_card():
    fake = FakeLithic()
    card = fake.own_card(limit_minor=2000)
    cards = lithic_card.attach(S, cast("Lithic", fake), policy=NO_POLICY)  # read-only, the default
    with payment(agent_name="a", idempotency_key="k", prev_hash=None), pytest.raises(ValueError, match="read-only"):
        cards.use(card.token, Money("500.00", "USD"))
    assert fake.writes == 0

    issuing, cards = stripe_cards(cardholder=None)  # Stripe: read-only without a cardholder
    cid = issuing.own_card(2000)
    with payment(agent_name="a", idempotency_key="k2", prev_hash=None), pytest.raises(ValueError, match="read-only"):
        cards.use(cid, Money("500.00", "USD"))
    assert issuing.writes == 0


def test_a_capture_then_a_released_hold_is_settled():
    issuing, cards = stripe_cards(cardholder=None)
    cid = issuing.own_card(200000)
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        cards.paying_with(cid, merchant="Example Hotel")
        issuing.script = "captured"
        issuing.charge(cid)  # the stay: captured 1179.50
        issuing.script = "reversed"
        issuing.charge(cid)  # a hold for incidentals, released
        issuing.auths[cid][1]["created"] += 1
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert r["outcome"]["status"] == "settled" and r["amountSettled"] == {"amount": "1179.5", "currency": "USD"}
    assert verify([r], [S.public_key()], checks=[CardChecks()]).ok


def test_two_captures_count_both_and_the_policy_sees_them():
    from linkhash.provo import policy

    limits = policy(policy_id="trip", budget={"USD": "3000"}, receipts=[])
    issuing, cards = stripe_cards(policy=limits)
    cid = issuing.own_card(None)
    issuing.script = "captured"
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        cards.use(cid, Money("1200.00", "USD"), merchant="Example Air")  # a per-authorization limit
        issuing.charge(cid)  # the merchant charges once more within it
        issuing.auths[cid][1]["created"] += 1
    assert limits.spent == {"USD": "2359"}  # what was charged, not the 1200 decided
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert r["amountSettled"] == {"amount": "2359", "currency": "USD"} and r["railDetail"]["authorizations"] == 2
    assert "settled_above_ceiling" in r["anomalies"]  # charged above the most it was decided at


def test_a_pending_hold_resolves_with_the_capture_counted():
    issuing = FakeIssuing()
    client = stripe.StripeClient("sk_test_fake", http_client=issuing)
    cards = stripe_card.attach(S, client, policy=NO_POLICY)
    cid = issuing.own_card(200000)
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        cards.paying_with(cid, merchant="Example Hotel")
        issuing.script = "captured"
        issuing.charge(cid)  # the stay, captured
        issuing.script = "authorized"
        issuing.charge(cid)  # an incidentals hold, still open
        issuing.auths[cid][1]["created"] += 1
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert r["outcome"]["status"] == "pending"  # the hold can still be captured
    issuing.auths[cid][1]["status"] = "reversed"  # later, it's released
    done = present(stripe_card.resolve(r, prev_hash=r["receiptHash"], signer=S, stripe_client=client)).to_dict()
    assert done["outcome"]["status"] == "settled" and done["amountSettled"] == {"amount": "1179.5", "currency": "USD"}


def test_a_lower_case_currency_is_the_same_currency():
    """max_money in "usd": the card's charges are in USD, so nothing settled in another currency."""
    issuing, cards = stripe_cards()
    issuing.script = "captured"
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        cards.issue(Money("1180.00", "usd"), merchant="Example Air")
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert r["intent"]["maxMoney"] == {"amount": "1180.00", "currency": "USD"}
    assert r["outcome"]["status"] == "settled" and r["anomalies"] is None, r["anomalies"]

    with payment(agent_name="a", idempotency_key="k2", prev_hash=None) as p:
        cards.issue(Money("1000.00", "usd"), merchant="Example Air")  # the capture, 1179.50, is over it
    assert p.receipt is not None
    assert p.receipt.to_dict()["anomalies"] == ["settled_above_ceiling", "settled_above_offer"]


def test_a_card_is_free_again_after_its_check_fails():
    """The policy's engine failed (it refuses then): the card isn't left "in use". The engine answers the next time
    (the cards are attached with their policy once, so the second payment is decided by it too)."""
    from linkhash.provo import Decision, PolicyBlocked, policy

    class DownOnce:
        asked = 0

        def decide(self, request):
            self.asked += 1
            if self.asked == 1:
                raise RuntimeError("the policy service is down")
            return Decision("allow")

    issuing, cards = stripe_cards(cardholder=None, policy=policy(policy_id="org", decider=DownOnce()))
    cid = issuing.own_card(200000)
    with (
        pytest.raises(PolicyBlocked, match="engine_error"),
        payment(agent_name="a", idempotency_key="k", prev_hash=None),
    ):
        cards.paying_with(cid, merchant="Example Hotel")
    with payment(agent_name="a", idempotency_key="k2", prev_hash=None) as p:
        cards.paying_with(cid, merchant="Example Hotel")  # not "paying in another open block"
        issuing.charge(cid)
    assert p.receipt is not None
    assert p.receipt.status == "settled"


def test_resolve_takes_no_charge_from_before_the_purchase_began():
    """A pending purchase on a card whose previous purchase was charged just before it began:
    that charge isn't this purchase's."""
    issuing = FakeIssuing()
    client = stripe.StripeClient("sk_test_fake", http_client=issuing)
    cards = stripe_card.attach(S, client, policy=NO_POLICY)
    cid = issuing.own_card(200000)
    issuing.script = "captured"
    issuing.charge(cid)  # the previous purchase's capture...
    issuing.auths[cid][0]["created"] -= 30  # ...30 seconds before this one began
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        cards.paying_with(cid, merchant="Example Hotel", keep_open=True)  # the merchant charges later
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert r["outcome"]["status"] == "pending"
    assert stripe_card.resolve(r, prev_hash=r["receiptHash"], signer=S, stripe_client=client) is None
