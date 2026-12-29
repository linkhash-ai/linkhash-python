"""The card adapter, offline: stripe-python 17.0.0 talks to an in-memory
Issuing (through the SDK's own HTTPClient hook), and each way a card purchase
can end becomes the right receipt, linked into one verifiable chain."""

import json
import time

import pytest

stripe = pytest.importorskip("stripe", reason="install with: uv run --group rails ...")

from support.stripe_issuing import FakeIssuing  # noqa: E402
from support.values import present  # noqa: E402

from linkhash.provo import NO_POLICY, LocalSigner, Money, payment, seal, verify  # noqa: E402
from linkhash.provo.rails.card.stripe import CardChecks, attach, resolve  # noqa: E402

SEED = bytes(range(32))
HOLDER = "ich_test1"


@pytest.fixture
def issuing():
    return FakeIssuing()


def client(issuing):
    return stripe.StripeClient("sk_test_fake", http_client=issuing)


def buy(cards, *, key="k1", prev=None, keep_open=False, mandate=None):
    with payment(agent_name="trip-agent", idempotency_key=key, prev_hash=prev, mandate_ref=mandate) as p:
        card = cards.issue(
            Money("1180.00", "USD"), merchant="Example Air", categories=["airlines_air_carriers"], keep_open=keep_open
        )
        assert card.number == "4242424242424242" and card.cvc == "123"  # for the agent's checkout
    return p.receipt


def test_a_captured_purchase(issuing):
    cards = attach(LocalSigner(SEED), client(issuing), policy=NO_POLICY, issuing=True, cardholder=HOLDER)
    r = present(buy(cards, mandate="ap2:intent:trip-sg")).to_dict()
    assert r["outcome"]["status"] == "settled" and r["railReference"] == "iauth_1"
    assert r["amountSettled"] == {"amount": "1179.5", "currency": "USD"}
    assert r["intent"]["maxMoney"] == {"amount": "1180.00", "currency": "USD"}
    assert r["intent"]["to"] == {"name": "Example Air"} and r["intent"]["mandateRef"] == "ap2:intent:trip-sg"
    assert r["outcome"]["finalityClass"] == "reversible_window"
    assert issuing.cards["ic_1"]["status"] == "active"  # Provo never cancels a card: that's the app's call
    assert r["railDetail"]["merchantName"] == "Example Air" and r["railDetail"]["limitMinor"] == 118000
    text = json.dumps(r)
    assert "4242424242424242" not in text and '"123"' not in text  # number and CVC never recorded


def test_each_ending_and_one_chain(issuing):
    signer = LocalSigner(SEED)
    cards = attach(signer, client(issuing), policy=NO_POLICY, issuing=True, cardholder=HOLDER)
    chain, prev = [], None
    endings = ["declined:verification_failed", "captured", "declined:spending_controls", "reversed", "none"]
    for script in [*endings, "declined:network_fallback"]:
        issuing.script = script
        r = buy(cards, key=f"k-{script}", prev=prev)
        assert r is not None
        chain.append(r.to_dict())
        prev = r.receipt_hash
    got = [(r["outcome"]["status"], (r["outcome"].get("error") or {}).get("code")) for r in chain]
    assert got == [
        ("failed", "credential_invalid"),  # 3-D Secure / verification: nothing moved
        ("settled", None),
        ("failed", "limit_exceeded"),  # over the card's own limit
        ("failed", "counterparty_rejected"),  # authorized, then released: nothing moved
        ("cancelled", None),  # nobody charged it
        ("failed", "rail_unavailable"),  # Stripe couldn't answer the card network: nothing moved, retry
    ]
    assert all(c["status"] == "active" for c in issuing.cards.values())  # left as they are
    report = verify(chain, [signer.public_key()], checks=[CardChecks()])
    assert report.ok, report.error


@pytest.mark.parametrize(
    "reason, code",
    [  # Stripe's request_history.reason, by what Stripe's API reference says each means
        ("network_fallback", "rail_unavailable"),  # Stripe timed out or erred answering the card network
        ("stripe_internal_error", "rail_unavailable"),
        ("webhook_timeout", "timeout"),  # your real-time authorization webhook didn't answer in time
        ("spending_controls", "limit_exceeded"),
        # the issuing program's limits: Stripe calls the name deprecated, yet its test mode sends it
        ("authorization_controls", "limit_exceeded"),
        ("suspected_fraud", "counterparty_rejected"),  # Stripe's own decision: POV's default, on purpose
        ("webhook_declined", "counterparty_rejected"),  # your issuing program's own decision
    ],
)
def test_each_decline_reason_gets_its_pov_code(issuing, reason, code):
    issuing.script = f"declined:{reason}"
    r = present(
        buy(attach(LocalSigner(SEED), client(issuing), policy=NO_POLICY, issuing=True, cardholder=HOLDER))
    ).to_dict()
    assert (r["outcome"]["status"], r["outcome"]["error"]["code"]) == ("failed", code)
    assert r["railDetail"]["declineReason"] == reason


def test_of_two_declines_in_one_second_the_later_is_named(issuing):
    """Stripe times an authorization to the whole second and lists newest first: two declines in the same second are
    told apart by that order, and the receipt names the later one. Before, the older was named."""
    issuing.at = int(time.time())  # one second for both
    card_id = issuing.own_card(5000)
    cards = attach(LocalSigner(SEED), client(issuing), policy=NO_POLICY)  # read-only: the agent's own card
    with payment(agent_name="a", idempotency_key="k1", prev_hash=None) as p:
        cards.paying_with(card_id, merchant="Example Air")
        issuing.script = "declined:card_inactive"
        issuing.charge(card_id)
        issuing.script = "declined:spending_controls"
        issuing.charge(card_id)
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert (r["railDetail"]["authorizations"], r["railDetail"]["declineReason"]) == (2, "spending_controls")
    assert r["outcome"]["error"]["message"] == "declined by the issuer (spending_controls)"


def test_the_same_key_gets_the_same_card(issuing):
    cards = attach(LocalSigner(SEED), client(issuing), policy=NO_POLICY, issuing=True, cardholder=HOLDER)
    issuing.script = "authorized"
    first = buy(cards, key="flight")
    assert first is not None
    second = buy(cards, key="flight", prev=first.receipt_hash)  # a retried block
    assert second is not None
    assert issuing.creates == 1 and first.to_dict()["railDetail"]["cardId"] == second.to_dict()["railDetail"]["cardId"]


def test_pending_capture_then_resolve(issuing):
    signer = LocalSigner(SEED)
    sc = client(issuing)
    cards = attach(signer, sc, policy=NO_POLICY, issuing=True, cardholder=HOLDER)
    issuing.script = "authorized"
    pending = buy(cards)
    assert pending is not None
    d = pending.to_dict()
    assert d["outcome"]["status"] == "pending" and d["outcome"]["pendingReason"] == "counterparty"
    assert issuing.cards["ic_1"]["status"] == "active"  # the merchant still has to capture
    assert resolve(pending, prev_hash=pending.receipt_hash, signer=signer, stripe_client=sc) is None
    issuing.auths["ic_1"][0].update(
        status="closed", transactions=[{"id": "ipi_9", "type": "capture", "amount": -118000}]
    )
    done = present(resolve(pending, prev_hash=pending.receipt_hash, signer=signer, stripe_client=sc)).to_dict()
    assert done["outcome"]["status"] == "settled" and done["amountSettled"]["amount"] == "1180"
    assert done["railDetail"]["resolvesReceiptId"] == pending.receipt_id and issuing.cards["ic_1"]["status"] == "active"
    report = verify([d, done], [signer.public_key()], checks=[CardChecks()])
    assert report.ok, report.error


def test_issuing_fails_and_outside_a_block(issuing):
    cards = attach(
        LocalSigner(SEED),
        stripe.StripeClient("sk_test_fake", http_client=issuing),
        policy=NO_POLICY,
        issuing=True,
        cardholder=HOLDER,
    )
    with pytest.raises(RuntimeError, match="inside a payment"):
        cards.issue(Money("10.00", "USD"))

    class Down(FakeIssuing):
        def request(self, method, url, headers, post_data=None, *, _usage=None):
            return json.dumps({"error": {"type": "api_error", "message": "down"}}), 500, {}

    down = attach(
        LocalSigner(SEED),
        stripe.StripeClient("sk_test_fake", http_client=Down(), max_network_retries=0),
        policy=NO_POLICY,
        issuing=True,
        cardholder=HOLDER,
    )
    with pytest.raises(stripe.APIError), payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        down.issue(Money("10.00", "USD"))
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert r["outcome"]["status"] == "failed" and r["outcome"]["error"]["code"] == "rail_unavailable"
    assert r["intent"]["maxMoney"] is None  # no card, nothing could be paid


def test_one_card_used_again_and_again(issuing):
    """Issue a card once, then pay later purchases with it: each block sets its per-authorization
    limit, and its receipt counts only the authorizations made during that block."""
    signer = LocalSigner(SEED)
    sc = client(issuing)
    cards = attach(signer, sc, policy=NO_POLICY, issuing=True, cardholder=HOLDER)
    first = buy(cards, key="first")
    assert first is not None
    card_id = first.to_dict()["railDetail"]["cardId"]
    chain, prev = [first.to_dict()], first.receipt_hash
    for script in ["captured", "declined:spending_controls", "authorized"]:
        issuing.script = script
        with payment(agent_name="trip-agent", idempotency_key=f"again-{script}", prev_hash=prev) as p:
            card = cards.use(card_id, Money("1180.00", "USD"), merchant="Example Air")
            assert card.id == card_id and card.number == "4242424242424242"
        assert p.receipt is not None
        chain.append(p.receipt.to_dict())
        prev = p.receipt.receipt_hash
    assert issuing.creates == 1 and issuing.updates == [(card_id, "per_authorization")] * 3
    got = [(r["outcome"]["status"], r.get("railReference"), r["railDetail"].get("reused")) for r in chain]
    assert got == [
        ("settled", "iauth_1", None),
        ("settled", "iauth_1_2", True),  # its own authorization, not the first block's
        ("failed", None, True),
        ("pending", None, True),
    ]
    pending = chain[-1]
    later = pending["railDetail"]["authorizationId"]
    issuing.script = "captured"
    with payment(agent_name="trip-agent", idempotency_key="again-after", prev_hash=prev) as p:
        cards.use(card_id, Money("10.00", "USD"))  # another purchase on the same card, before the capture
    next(a for a in issuing.auths[card_id] if a["id"] == later).update(
        status="closed", transactions=[{"id": "ipi_late", "type": "capture", "amount": -118000}]
    )
    assert p.receipt is not None
    done = present(resolve(pending, prev_hash=p.receipt.receipt_hash, signer=signer, stripe_client=sc)).to_dict()
    assert done["railReference"] == later and done["amountSettled"]["amount"] == "1180"  # not the later purchase
    report = verify([*chain, p.receipt.to_dict(), done], [signer.public_key()], checks=[CardChecks()])
    assert report.ok, report.error


def test_one_open_block_per_card_and_cancel(issuing):
    cards = attach(LocalSigner(SEED), client(issuing), policy=NO_POLICY, issuing=True, cardholder=HOLDER)
    card_id = present(buy(cards, key="first")).to_dict()["railDetail"]["cardId"]
    with payment(agent_name="a", idempotency_key="outer", prev_hash=None):
        cards.use(card_id, Money("5.00", "USD"))
        with payment(agent_name="a", idempotency_key="inner", prev_hash=None), pytest.raises(RuntimeError):
            cards.use(card_id, Money("5.00", "USD"))  # the card is paying in the outer block
    assert cards.cancel(card_id) and issuing.cards[card_id]["status"] == "canceled"


def test_every_page_of_a_card_s_charges_is_counted(issuing):
    """Catches a purchase counted from Stripe's first page of 100 charges."""
    cid = issuing.own_card(None)
    with payment(agent_name="trip-agent", idempotency_key="k", prev_hash=None) as p:
        attach(LocalSigner(SEED), client(issuing), policy=NO_POLICY).paying_with(cid, merchant="Example Air")
        for _ in range(120):
            issuing.charge(cid)
    r = present(p.receipt).to_dict()
    assert r["railDetail"]["authorizations"] == 120
    assert r["amountSettled"] == {"amount": "141540", "currency": "USD"}  # 120 captures of 1179.50


def test_a_card_is_issued_with_the_limit_categories_and_account_you_give(issuing):
    """What Stripe is asked for: max_money in all, not for each charge, in your categories only, from the financial
    account you name; and use() keeps the categories. Catches a card that may spend more, elsewhere, or from another
    account."""
    cards = attach(
        LocalSigner(SEED),
        client(issuing),
        policy=NO_POLICY,
        issuing=True,
        cardholder=HOLDER,
        financial_account="fa_trips",
    )
    airlines = {"categories": ["airlines_air_carriers"], "merchant": "Example Air"}
    with payment(agent_name="a", idempotency_key="k1", prev_hash=None):
        card = cards.issue(Money("1180.00", "USD"), **airlines)
    with payment(agent_name="a", idempotency_key="k2", prev_hash=None):
        cards.use(card.id, Money("20.00", "USD"), **airlines)
    asked, again = issuing.forms
    limit, category = "spending_controls[spending_limits][0]", "spending_controls[allowed_categories][0]"
    assert (asked[f"{limit}[amount]"], asked[f"{limit}[interval]"]) == ("118000", "all_time")
    assert (again[f"{limit}[amount]"], again[f"{limit}[interval]"]) == ("2000", "per_authorization")
    assert asked[category] == again[category] == "airlines_air_carriers"
    assert asked["financial_account_v2"] == "fa_trips"


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (lambda r: r.update(railReference="iauth_another"), "railReference isn't the card's authorization"),
        (lambda r: r["railDetail"].update(cardId="card_123"), "railDetail.cardId isn't a stripe card id"),
    ],
    ids=["another-charge", "not-a-card"],
)
def test_the_checks_catch_a_receipt_that_names_another_charge_or_no_card(issuing, change, why):
    """Catches a receipt, signed as any other, that says it settled by a charge its card never made."""
    signer = LocalSigner(SEED)
    r = present(buy(attach(signer, client(issuing), policy=NO_POLICY, issuing=True, cardholder=HOLDER))).to_dict()
    change(r)
    body = {k: v for k, v in r.items() if k not in ("prevReceiptHash", "receiptHash", "signature")}
    report = verify([seal(body, None, signer)], [signer.public_key()], checks=[CardChecks()])
    assert not report.ok and why in present(report.error)
