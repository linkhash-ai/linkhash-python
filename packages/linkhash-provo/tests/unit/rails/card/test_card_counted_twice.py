"""One charge counted by two purchases: a card reused while a purchase on it is still pending, or one card
paying in two processes at once, can make two receipts count the same charge. Provo can't
tell them apart while paying (it keeps no state), so verify catches it afterwards: CardChecks looks across
every chain. Offline, against an in-memory Issuing."""

import contextvars

import pytest

stripe = pytest.importorskip("stripe", reason="install with: uv run --group rails ...")

from linkhash.core import seal  # noqa: E402
from support.stripe_issuing import FakeIssuing  # noqa: E402
from support.values import present  # noqa: E402

from linkhash.provo import NO_POLICY, LocalSigner, payment, verify  # noqa: E402
from linkhash.provo.rails.card.stripe import CardChecks, attach, resolve  # noqa: E402

SEED = bytes(range(32))
SIGNER = LocalSigner(SEED)


def _setup():
    issuing = FakeIssuing()
    client = stripe.StripeClient("sk_test_fake", http_client=issuing)
    return issuing, client, attach(SIGNER, client, policy=NO_POLICY)


def _checked(receipts):
    return verify(receipts, [SIGNER.public_key()], checks=[CardChecks()])


def test_a_later_purchase_s_charge_taken_by_a_pending_one_is_caught():
    issuing, client, cards = _setup()
    cid = issuing.own_card(200000)
    with payment(agent_name="trip-agent", idempotency_key="hotel", prev_hash=None) as a:
        cards.paying_with(cid, merchant="Example Hotel", keep_open=True)  # the hotel charges later
    assert a.receipt is not None
    hotel = a.receipt.to_dict()
    with payment(agent_name="trip-agent", idempotency_key="flight", prev_hash=hotel["receiptHash"]) as b:
        cards.paying_with(cid, merchant="Example Air")
        issuing.charge(cid)  # the airline's charge, in the flight's block
    assert b.receipt is not None
    flight = b.receipt.to_dict()
    resolved = present(resolve(hotel, prev_hash=flight["receiptHash"], signer=SIGNER, stripe_client=client)).to_dict()
    assert resolved["railReference"] == flight["railReference"]  # the hotel's resolution took the airline's charge
    report = _checked([hotel, flight, resolved])
    assert report.error is not None
    assert not report.ok and "counted by two purchases" in report.error and report.broken_at == resolved["receiptId"]


def test_a_pending_purchase_s_late_charge_taken_by_the_next_one_is_caught():
    issuing, client, cards = _setup()
    cid = issuing.own_card(200000)
    with payment(agent_name="trip-agent", idempotency_key="hotel", prev_hash=None) as a:
        cards.paying_with(cid, merchant="Example Hotel", keep_open=True)
    assert a.receipt is not None
    hotel = a.receipt.to_dict()
    with payment(agent_name="trip-agent", idempotency_key="flight", prev_hash=hotel["receiptHash"]) as b:
        cards.paying_with(cid, merchant="Example Air", keep_open=True)
        issuing.charge(cid)  # the hotel's late charge lands while the flight's block is open
    assert b.receipt is not None
    flight = b.receipt.to_dict()
    resolved = present(resolve(hotel, prev_hash=flight["receiptHash"], signer=SIGNER, stripe_client=client)).to_dict()
    report = _checked([hotel, flight, resolved])
    assert report.error is not None
    assert not report.ok and "counted by two purchases" in report.error


def test_one_card_paying_in_two_instances_at_once_is_caught_across_their_chains():
    """Two instances of one agent (same name, same key, a chain each), each with its own attach, so neither
    sees the other's open block: both receipts count the one charge."""
    issuing = FakeIssuing()
    client = stripe.StripeClient("sk_test_fake", http_client=issuing)
    one, two = attach(SIGNER, client, policy=NO_POLICY), attach(SIGNER, client, policy=NO_POLICY)
    cid = issuing.own_card(200000)
    ctx = {k: contextvars.copy_context() for k in ("one", "two")}
    blocks = {k: payment(agent_name="trip-agent", idempotency_key=k, prev_hash=None) for k in ("one", "two")}
    ps = {k: ctx[k].run(blocks[k].__enter__) for k in ("one", "two")}
    ctx["one"].run(one.paying_with, cid, merchant="Example Hotel")
    ctx["two"].run(two.paying_with, cid, merchant="Example Air")
    issuing.charge(cid)
    for k in ("one", "two"):
        ctx[k].run(blocks[k].__exit__, None, None, None)
    receipts = [present(ps[k].receipt).to_dict() for k in ("one", "two")]
    assert all(r["outcome"]["status"] == "settled" for r in receipts)
    report = _checked(receipts)
    assert report.error is not None
    assert not report.ok and "counted by two purchases" in report.error


def test_a_pending_purchase_resolved_by_its_own_charge_passes():
    issuing, client, cards = _setup()
    cid = issuing.own_card(200000)
    with payment(agent_name="trip-agent", idempotency_key="hotel", prev_hash=None) as a:
        cards.paying_with(cid, merchant="Example Hotel", keep_open=True)
    assert a.receipt is not None
    hotel = a.receipt.to_dict()
    issuing.charge(cid)  # the hotel's own charge, later
    resolved = present(resolve(hotel, prev_hash=hotel["receiptHash"], signer=SIGNER, stripe_client=client)).to_dict()
    assert resolved["outcome"]["status"] == "settled"
    assert _checked([hotel, resolved]).ok


def test_the_last_of_many_charges_counted_twice_is_caught():
    """Catches a long purchase's charges cut on its receipt, so that one past the cut could be counted again."""
    issuing, client, cards = _setup()
    issuing.script = "authorized"
    cid = issuing.own_card(None)
    with payment(agent_name="trip-agent", idempotency_key="hotel", prev_hash=None) as a:
        cards.paying_with(cid, merchant="Example Hotel")
        for _ in range(40):
            issuing.charge(cid)
    hotel = present(a.receipt).to_dict()
    with payment(agent_name="trip-agent", idempotency_key="flight", prev_hash=hotel["receiptHash"]) as b:
        cards.paying_with(cid, merchant="Example Air", keep_open=True)
    waiting = present(b.receipt).to_dict()
    # the flight's own chain says the hotel's last charge is its own, as a second agent counting it would
    detail = {**waiting["railDetail"], "authorizationIds": issuing.auths[cid][-1]["id"]}
    flight = seal({**waiting, "railDetail": detail}, hotel["receiptHash"], SIGNER)
    report = _checked([hotel, flight])
    assert not report.ok and "counted by two purchases" in present(report.error)
