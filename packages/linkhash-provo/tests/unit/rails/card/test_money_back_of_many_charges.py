"""One purchase of many charges, as a trip's or an order's shipped in parts: what came back on any of them, and its
receipt when linkhash-provo 0.1.0 wrote it, which cut the list of its charges at 256 characters. Offline."""

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, cast

import pytest

stripe = pytest.importorskip("stripe", reason="install with: uv run --group rails ...")

from support.lithic_sandbox import FakeLithic  # noqa: E402
from support.stripe_issuing import FakeIssuing  # noqa: E402
from support.values import present  # noqa: E402

from linkhash.provo import NO_POLICY, LocalSigner, check_refunds, payment, seal, verify  # noqa: E402
from linkhash.provo.rails.card import CardChecks  # noqa: E402
from linkhash.provo.rails.card import lithic as card_lithic  # noqa: E402
from linkhash.provo.rails.card import stripe as card_stripe  # noqa: E402

if TYPE_CHECKING:
    from lithic import Lithic

KEY = LocalSigner(bytes(range(32)))


def lithic_purchase(lithic, card, key="k1", *, merchants=("Example Air",) * 8, clear=True) -> dict:
    """A purchase of 1.00 at each of these merchants, cleared or still open: its receipt."""
    cards = card_lithic.attach(KEY, cast("Lithic", lithic), policy=NO_POLICY)
    with payment(agent_name="trip-agent", idempotency_key=key, prev_hash=None) as p:
        cards.paying_with(card.token, merchant="Example Air")
        for name in merchants:
            t = lithic.transactions.simulate_authorization(amount=100, descriptor=name, pan=card.pan)
            if clear:
                lithic.transactions.simulate_clearing(token=t.token)
    return present(p.receipt).to_dict()


def stripe_purchase(issuing, card, charges=8, key="k1") -> dict:
    cards = card_stripe.attach(KEY, stripe_client(issuing), policy=NO_POLICY)
    with payment(agent_name="trip-agent", idempotency_key=key, prev_hash=None) as p:
        cards.paying_with(card, merchant="Example Air")
        for _ in range(charges):
            issuing.charge(card)
    return present(p.receipt).to_dict()


def stripe_client(issuing):
    return stripe.StripeClient("sk_test_fake", http_client=issuing)


def back(receipts, **client) -> list[tuple]:
    report = check_refunds(receipts, **client)
    assert not report.unchecked, report.unchecked
    return [(m.receipt_id, m.kind, present(m.amount)["amount"]) for m in report.found]


def as_0_1_0_wrote(r: dict) -> dict:
    """The receipt with its lists cut as linkhash-provo 0.1.0 cut them, signed again."""
    detail = {**r["railDetail"], "authorizationIds": r["railDetail"]["authorizationIds"][:256]}
    body = {k: v for k, v in r.items() if k not in ("prevReceiptHash", "receiptHash", "signature")}
    return seal({**body, "railDetail": detail}, None, KEY)


def test_every_refund_of_a_lithic_purchase_is_counted():
    """Catches a refund measured against one of the purchase's charges, and so cut to that one's amount, or one at
    another of its merchants missed."""
    lithic, bought = FakeLithic(), datetime.now(UTC)
    lithic.at, card = bought, lithic.own_card(limit_minor=0)
    r = lithic_purchase(lithic, card, merchants=("Example Air",) * 7 + ("Hotel X",))
    lithic.at = bought + timedelta(seconds=1)
    for amount, name in ((700, "Example Air"), (60, "Hotel X"), (50, "Elsewhere")):
        lithic.transactions.simulate_return(amount=amount, descriptor=name, pan=card.pan)
    rid = r["receiptId"]
    assert back([r], lithic_client=lithic) == [(rid, "refund", "7"), (rid, "refund", "0.6")]


def test_a_lithic_refund_after_the_next_purchase_s_first_charge_is_that_purchase_s():
    """Catches the next purchase told by its last charge alone: a refund between its charges would be this one's."""
    lithic, bought = FakeLithic(), datetime.now(UTC)
    lithic.at, card = bought, lithic.own_card(limit_minor=0)
    a = lithic_purchase(lithic, card)
    cards = card_lithic.attach(KEY, cast("Lithic", lithic), policy=NO_POLICY)
    with payment(agent_name="trip-agent", idempotency_key="k2", prev_hash=a["receiptHash"]) as p:
        cards.paying_with(card.token, merchant="Example Air")
        for second in (1, 3):
            lithic.at = bought + timedelta(seconds=second)
            t = lithic.transactions.simulate_authorization(amount=100, descriptor="Example Air", pan=card.pan)
            lithic.transactions.simulate_clearing(token=t.token)
        lithic.at = bought + timedelta(seconds=2)
        lithic.transactions.simulate_return(amount=100, descriptor="Example Air", pan=card.pan)
    b = present(p.receipt).to_dict()
    assert back([a, b], lithic_client=lithic) == [(b["receiptId"], "refund", "1")]


def returned(lithic, card, minor, at, **fields):
    """A merchant's refund at this time, its transaction changed as the fields say."""
    lithic.at = at
    t = lithic.transactions.simulate_return(amount=minor, descriptor="Example Air", pan=card.pan)
    for name, value in fields.items():
        setattr(t, name, value)


def test_lithic_refunds_add_up_to_at_most_what_the_purchase_captured():
    """The purchase's second charge was voided: it captured nothing. Catches more told as back than was paid."""
    lithic, bought = FakeLithic(), datetime.now(UTC)
    lithic.at, card = bought, lithic.own_card(limit_minor=0)
    cards = card_lithic.attach(KEY, cast("Lithic", lithic), policy=NO_POLICY)
    with payment(agent_name="trip-agent", idempotency_key="k1", prev_hash=None) as p:
        cards.paying_with(card.token, merchant="Example Air")
        cleared, voided = (
            lithic.transactions.simulate_authorization(amount=500, descriptor="Example Air", pan=card.pan)
            for _ in range(2)
        )
        lithic.transactions.simulate_clearing(token=cleared.token)
        lithic.transactions.simulate_void(token=voided.token)
    r = present(p.receipt).to_dict()
    r["railDetail"]["authorizationIds"] = ",".join(lithic.txs)  # it names both
    for amount in (300, 900):
        returned(lithic, card, amount, bought + timedelta(seconds=1))
    found = card_lithic.money_back(r, receipts=[r], lithic_client=cast("Lithic", lithic))
    assert [present(m.amount)["amount"] for m in found] == ["3", "2"]


@pytest.mark.parametrize(
    ("fields", "back_"),
    [({"amount": -500, "settled_amount": -300}, "3"), ({"amount": -500, "settled_amount": 0}, "5")],
    ids=["what settled", "what it was for, when Lithic says nothing settled"],
)
def test_a_lithic_refund_is_what_settled(fields, back_):
    lithic, bought = FakeLithic(), datetime.now(UTC)
    lithic.at, card = bought, lithic.own_card(limit_minor=0)
    r = lithic_purchase(lithic, card)
    returned(lithic, card, 500, bought + timedelta(seconds=1), **fields)
    assert back([r], lithic_client=lithic) == [(r["receiptId"], "refund", back_)]


def test_a_lithic_refund_that_names_no_amount_is_none():
    lithic, bought = FakeLithic(), datetime.now(UTC)
    lithic.at, card = bought, lithic.own_card(limit_minor=0)
    r = lithic_purchase(lithic, card)
    returned(lithic, card, 500, bought + timedelta(seconds=1), amount=0, settled_amount=0)
    assert back([r], lithic_client=lithic) == []


def test_which_purchase_a_lithic_refund_in_the_same_second_is_for():
    """Lithic's times are whole seconds: one in the second of a purchase's first charge is that purchase's."""
    lithic, bought = FakeLithic(), datetime.now(UTC)
    lithic.at, card = bought, lithic.own_card(limit_minor=0)
    a = lithic_purchase(lithic, card)
    returned(lithic, card, 100, bought)
    lithic.at = later = bought + timedelta(seconds=2)
    b = lithic_purchase(lithic, card, "k2")
    returned(lithic, card, 200, later)
    assert back([a, b], lithic_client=lithic) == [(a["receiptId"], "refund", "1"), (b["receiptId"], "refund", "2")]


def test_a_later_purchase_still_open_takes_no_refund_from_a_settled_one():
    """Catches a charge that never settled ending the refunds of the purchase before it."""
    lithic, bought = FakeLithic(), datetime.now(UTC)
    lithic.at, card = bought, lithic.own_card(limit_minor=0)
    a = lithic_purchase(lithic, card)
    lithic.at = bought + timedelta(seconds=1)
    b = lithic_purchase(lithic, card, "k2", clear=False)
    assert b["outcome"]["status"] == "pending"
    returned(lithic, card, 100, bought + timedelta(seconds=2))
    assert back([a, b], lithic_client=lithic) == [(a["receiptId"], "refund", "1")]


@pytest.mark.parametrize("charges", [8, 120])
def test_a_dispute_of_any_charge_of_a_lithic_purchase_is_found(charges):
    """Catches disputes read for the purchase's last charge alone, or asked for more charges at once than Lithic
    takes (50)."""
    lithic = FakeLithic()
    r = lithic_purchase(lithic, lithic.own_card(limit_minor=0), merchants=("Example Air",) * charges)
    ids = r["railDetail"]["authorizationIds"].split(",")
    assert len(ids) == charges and ids[0] != r["railReference"]
    lithic.disputes.add(ids[0], "CASE_WON", 100)
    lithic.disputes.add(ids[min(50, charges // 2)], "SUBMITTED", 50)  # of 120, the first of the second fifty
    assert back([r], lithic_client=lithic) == [(r["receiptId"], "dispute", "1"), (r["receiptId"], "dispute", "0.5")]


def test_what_came_back_on_any_charge_of_a_stripe_purchase_is_found():
    """Catches refunds or disputes read for the purchase's last charge alone."""
    issuing = FakeIssuing()
    r = stripe_purchase(issuing, issuing.own_card(None))
    first, second, *_ = r["railDetail"]["authorizationIds"].split(",")
    assert r["railReference"] not in (first, second)
    issuing.refund(first, 30000)
    issuing.dispute(second, "won", 20000)
    rid = r["receiptId"]
    assert back([r], stripe_client=stripe_client(issuing)) == [(rid, "refund", "300"), (rid, "dispute", "200")]


def test_a_purchase_whose_charges_0_1_0_cut_says_so_when_it_is_read_again():
    """Its receipt names six of its eight charges and part of a seventh. Catches it left pending for good with no
    word, settled at what six charges came to, or its refunds told as all there were."""
    lithic = FakeLithic()
    held = as_0_1_0_wrote(lithic_purchase(lithic, lithic.own_card(limit_minor=0), clear=False))
    for token in list(lithic.txs):
        lithic.transactions.simulate_clearing(token=token)
    client = cast("Lithic", lithic)
    with pytest.raises(ValueError, match="names only some of its charges"):
        card_lithic.resolve(held, prev_hash=held["receiptHash"], signer=KEY, lithic_client=client)
    settled = as_0_1_0_wrote(lithic_purchase(lithic, lithic.own_card(limit_minor=0)))
    with pytest.raises(ValueError, match="names only some of its charges"):
        card_lithic.money_back(settled, receipts=[settled], lithic_client=client)


def test_the_piece_of_an_id_0_1_0_left_isn_t_a_charge():
    """Two honest purchases on one card, whose cut lists end in the same start of an id. Catches it read as one charge
    counted twice; and a whole charge named by both still is one."""
    issuing = FakeIssuing()
    card = issuing.own_card(None)
    one = stripe_purchase(issuing, card, 2)

    def names(r, ids):
        text = ",".join(ids)
        assert len(text) > 256
        return as_0_1_0_wrote({**r, "railDetail": {**r["railDetail"], "authorizationIds": text}})

    def ids(letter):
        return [f"iauth_1T{letter * 21}{n}" for n in range(9)]  # 30 characters each: 8 whole ones fit, and 8 more

    two = {**one, "receiptId": "rcpt_two", "idempotencyKey": "k2"}
    a, b = names(one, ids("a")), names(two, ids("b"))
    assert a["railDetail"]["authorizationIds"][-9:] == b["railDetail"]["authorizationIds"][-9:] == ",iauth_1T"
    checks = [CardChecks()]
    assert verify([a, b], [KEY.public_key()], checks=checks).ok
    again = names(two, [*ids("b")[:7], *ids("a")[7:]])  # the eighth, the last whole one
    report = verify([a, again], [KEY.public_key()], checks=checks)
    assert not report.ok and "counted by two purchases" in present(report.error)


def test_a_receipt_that_names_no_card_isn_t_told_as_without_refunds():
    """A receipt so long that its details were left out. Catches a refund that can't be looked for read as none."""
    lithic = FakeLithic()
    r = lithic_purchase(lithic, lithic.own_card(limit_minor=0), merchants=("Example Air",))
    r["railDetail"] = {"rail": "card", "issuer": "lithic"}
    with pytest.raises(ValueError, match="records no card"):
        card_lithic.money_back(r, receipts=[r], lithic_client=cast("Lithic", lithic))
