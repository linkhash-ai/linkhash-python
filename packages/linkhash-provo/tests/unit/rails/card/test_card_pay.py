"""Cards through provo.pay: the card named (card=: paying_with), limited for the purchase (card= with card_limit=:
cards.use) or issued for it (card_limit=: cards.issue), then your charge step, in one block. A policy decides at the
card's limit, before the card is handed over. Offline, against an in-memory Issuing."""

import pytest

stripe = pytest.importorskip("stripe", reason="install with: uv run --group rails ...")

from support.stripe_issuing import FakeIssuing  # noqa: E402
from support.values import present  # noqa: E402

from linkhash import provo  # noqa: E402
from linkhash.provo import NO_POLICY, LocalSigner, Money, PolicyBlocked, policy  # noqa: E402
from linkhash.provo.rails.card.stripe import attach  # noqa: E402

SIGNER = LocalSigner(bytes(range(32)))
URL = "https://air.example/checkout"


@pytest.fixture
def issuing():
    return FakeIssuing()


def block(key):
    return {"agent_name": "trip-agent", "idempotency_key": key, "prev_hash": None}


def test_a_card_purchase_in_one_call(issuing):
    cards = attach(SIGNER, stripe.StripeClient("sk_test_fake", http_client=issuing), policy=NO_POLICY)  # read-only
    card_id, handed = issuing.own_card(120000), []

    def charge(card):  # you hand the card to the merchant, who charges it
        handed.append(card)
        issuing.charge(card)
        return "the merchant's answer"

    p = provo.pay(URL, rails=[cards], options=provo.card(card_id, charge=charge, merchant="Example Air"), **block("k1"))
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert p.rail == "card" and r["outcome"]["status"] == "settled" and p.response.raw == "the merchant's answer"
    assert handed == [card_id] and r["intent"]["maxMoney"] == {"amount": "1200", "currency": "USD"}
    assert r["intent"]["to"]["name"] == "Example Air" and issuing.writes == 0  # read-only: nothing written
    q = provo.quote(URL, rails=[cards], options=provo.card(card_id, charge=charge))
    assert q.status.value == "unsupported" and q.payable  # a card can't ask a price, and pays: its limit is the ceiling


def test_several_options_are_tried_in_your_order_never_reordered(issuing):
    """quote() and pay() try your options in the order you give them, and the first that can be paid pays: your
    order, never one of Provo's (to choose, quote() first, then give options= in yours). Catches an option chosen by
    anything but the order given."""
    cards = attach(SIGNER, stripe.StripeClient("sk_test_fake", http_client=issuing), policy=NO_POLICY)
    first, second, handed = issuing.own_card(120000), issuing.own_card(5000), []

    def charge(card):
        handed.append(card)
        issuing.charge(card)

    both = [provo.card(first, charge=charge), provo.card(second, charge=charge)]
    assert present(provo.pay(URL, rails=[cards], options=both, **block("k1")).receipt).status == "settled"
    assert present(provo.pay(URL, rails=[cards], options=both[::-1], **block("k2")).receipt).status == "settled"
    q = provo.quote(URL, rails=[cards], options=both[::-1])
    assert q.payable and len(q.alternatives) == 1  # the other option, quoted too
    provo.pay(q, rails=[cards], **block("k3"))  # pays what the quote chose: the first given
    assert handed == [first, second, second]


def test_a_policy_refuses_a_card_before_it_s_handed_over(issuing):
    limits = policy(policy_id="trip", max_per_tx={"USD": "100"})
    cards = attach(SIGNER, stripe.StripeClient("sk_test_fake", http_client=issuing), policy=limits)
    card_id, handed = issuing.own_card(120000), []  # a 1200 USD limit
    with pytest.raises(PolicyBlocked, match="per_tx_cap") as refused:
        provo.pay(URL, rails=[cards], options=provo.card(card_id, charge=handed.append), **block("k1"))
    assert refused.value.payment is not None
    assert refused.value.payment.receipt is not None
    assert handed == [] and refused.value.payment.receipt.status == "policy_blocked" and issuing.auths[card_id] == []


def test_a_merchant_allowlist_decides_a_card_by_the_merchant_s_site(issuing):
    """A card names no merchant before it's charged, so who it pays is your say: pay()'s url goes on the receipt as
    intent.to.url, and a policy's merchant_allowlist (hosts, origins, URLs, merchant ids) decides a card as it does
    every other rail, before the card is handed over."""
    listed = policy(policy_id="air", merchant_allowlist=["air.example"])
    cards = attach(SIGNER, stripe.StripeClient("sk_test_fake", http_client=issuing), policy=listed)
    card_id, handed = issuing.own_card(120000), []

    def charge(card):
        handed.append(card)
        issuing.charge(card)

    p = provo.pay(
        URL,
        rails=[cards],
        options=provo.card(card_id, charge=charge, merchant="Example Air"),
        **block("m1"),
    )
    assert p.receipt is not None
    assert p.receipt.status == "settled" and p.receipt.to_dict()["intent"]["to"] == {"name": "Example Air", "url": URL}
    with pytest.raises(PolicyBlocked, match="merchant_not_in_allowlist"):
        provo.pay(
            "https://hotel.example/pay",
            rails=[cards],
            options=provo.card(card_id, charge=charge),
            **block("m2"),
        )
    assert handed == [card_id]  # the other site never saw the card


def test_provo_limits_or_issues_the_card_when_asked(issuing):
    cards = attach(
        SIGNER,
        stripe.StripeClient("sk_test_fake", http_client=issuing),
        policy=NO_POLICY,
        issuing=True,
        cardholder="ich_test1",
    )
    card_id, handed = issuing.own_card(None), []

    def charge(card):  # the issued card: its id, and its number and CVC to pay with
        handed.append(card)
        issuing.charge(card.id)

    used = provo.pay(
        URL, rails=[cards], options=provo.card(card_id, charge=charge, limit=Money("1200", "USD")), **block("u1")
    )
    issued = provo.pay(URL, rails=[cards], options=provo.card(charge=charge, limit=Money("1200", "USD")), **block("i1"))
    assert [present(p.receipt).status for p in (used, issued)] == ["settled", "settled"]
    assert handed[0].id == card_id and handed[1].id != card_id and issuing.creates == 1
    assert used.receipt is not None
    assert used.receipt.to_dict()["intent"]["maxMoney"] == {"amount": "1200", "currency": "USD"}


def test_what_a_card_payment_refuses_before_anything_is_read(issuing):
    cards = attach(SIGNER, stripe.StripeClient("sk_test_fake", http_client=issuing), policy=NO_POLICY)
    with pytest.raises(TypeError, match="charge"):
        no_charge: dict = {}  # the charge step left out, as a dict: the type checker refuses the call too
        provo.pay(URL, rails=[cards], options=provo.card("ic_own1", **no_charge), **block("k"))
    with pytest.raises(ValueError, match="needs the cards attach"):
        provo.pay(URL, rails=[], options=provo.card("ic_own1", charge=print), **block("k"))
    with pytest.raises(TypeError, match="sync: provo.pay"):
        import asyncio

        asyncio.run(provo.apay(URL, rails=[cards], options=provo.card("ic_own1", charge=print), **block("k")))
    assert issuing.writes == 0


def test_your_charge_step_s_answer_reads_as_data(issuing):
    """Your charge step's answer, as it is: a dict through json(), with no HTTP status. Catches it left as it came (no
    json() to call)."""
    cards = attach(SIGNER, stripe.StripeClient("sk_test_fake", http_client=issuing), policy=NO_POLICY)
    card_id = issuing.own_card(120000)

    def charge(card):
        issuing.charge(card)
        return {"order": "ord_1"}

    options = provo.card(card_id, charge=charge, merchant="Example Air")
    p = provo.pay(URL, rails=[cards], options=options, **block("k-reply"))
    assert p.response.json() == {"order": "ord_1"} and p.response.status_code is None
