"""The card adapter's default, read-only: the agent issued the card itself, and Provo
only reads it (its limit) and its authorizations. Offline, against an in-memory Issuing."""

import pytest

stripe = pytest.importorskip("stripe", reason="install with: uv run --group rails ...")

from support.stripe_issuing import FakeIssuing  # noqa: E402
from support.values import present  # noqa: E402

from linkhash.provo import NO_POLICY, LocalSigner, OnePaymentPerBlock, payment, verify  # noqa: E402
from linkhash.provo.rails.card.stripe import CardChecks, attach, resolve  # noqa: E402

SEED = bytes(range(32))


@pytest.fixture
def issuing():
    return FakeIssuing()


def cards_for(issuing):
    return attach(LocalSigner(SEED), stripe.StripeClient("sk_test_fake", http_client=issuing), policy=NO_POLICY)


def pay(cards, issuing, card_id, *, key="k1", prev=None, keep_open=False):
    with payment(agent_name="trip-agent", idempotency_key=key, prev_hash=prev) as p:
        most = cards.paying_with(card_id, merchant="Example Air", keep_open=keep_open)
        issuing.charge(card_id)  # the agent pays at the merchant's checkout; the merchant charges the card
    return p.receipt, most


def test_a_captured_purchase_and_provo_writes_nothing(issuing):
    card_id = issuing.own_card(120000)
    r, most = pay(cards_for(issuing), issuing, card_id)
    assert r is not None
    r = r.to_dict()
    assert most == {"amount": "1200", "currency": "USD"}
    assert r["outcome"]["status"] == "settled" and r["amountSettled"] == {"amount": "1179.5", "currency": "USD"}
    assert r["intent"]["maxMoney"] == most  # the card's own limit, read from Stripe
    assert r["railDetail"]["cardId"] == card_id and r["railDetail"]["cardholder"] == "ich_own"
    assert issuing.writes == 0 and issuing.creates == 0 and issuing.updates == []  # read-only


def test_only_the_block_s_authorizations_count(issuing):
    cards = cards_for(issuing)
    card_id = issuing.own_card(120000, interval="daily")
    first, _ = pay(cards, issuing, card_id, key="first")
    issuing.script = "declined:spending_controls"
    assert first is not None
    second, _ = pay(cards, issuing, card_id, key="second", prev=first.receipt_hash)
    got = [(present(r).to_dict()["outcome"]["status"], present(r).to_dict()["railReference"]) for r in (first, second)]
    assert got == [("settled", "iauth_1"), ("failed", None)]  # not the first block's capture again
    assert second is not None
    report = verify([first.to_dict(), second.to_dict()], [LocalSigner(SEED).public_key()], checks=[CardChecks()])
    assert report.ok, report.error


def test_a_pending_purchase_resolves_to_its_own_charge(issuing):
    cards, signer = cards_for(issuing), LocalSigner(SEED)
    card_id = issuing.own_card(120000)
    with payment(agent_name="trip-agent", idempotency_key="later", prev_hash=None) as p:
        cards.paying_with(card_id, merchant="Example Air", keep_open=True)  # the merchant charges later
    assert p.receipt is not None
    pending = p.receipt.to_dict()
    assert pending["outcome"]["status"] == "pending"
    issuing.script = "captured"
    issuing.charge(card_id)
    sc = stripe.StripeClient("sk_test_fake", http_client=issuing)
    done = present(resolve(pending, prev_hash=p.receipt.receipt_hash, signer=signer, stripe_client=sc)).to_dict()
    assert done["outcome"]["status"] == "settled" and done["railReference"] == "iauth_1"


def test_cards_that_can_t_pay_and_one_block_each(issuing):
    cards = cards_for(issuing)
    frozen = issuing.own_card(5000, status="inactive")
    with payment(agent_name="a", idempotency_key="frozen", prev_hash=None) as p, pytest.raises(RuntimeError):
        cards.paying_with(frozen)
    assert p.receipt is None  # nothing paid, nothing recorded
    card_id = issuing.own_card(5000)
    with payment(agent_name="a", idempotency_key="outer", prev_hash=None):
        cards.paying_with(card_id)
        with pytest.raises(OnePaymentPerBlock):
            cards.paying_with(card_id)  # one purchase per block
        with payment(agent_name="a", idempotency_key="inner", prev_hash=None), pytest.raises(RuntimeError):
            cards.paying_with(card_id)  # the card is paying in the outer block
    with pytest.raises(RuntimeError, match="inside a payment"):
        cards.paying_with(card_id)
