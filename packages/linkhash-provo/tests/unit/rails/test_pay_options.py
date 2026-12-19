"""provo.pay(to, options=[...]) through your options, in your order, with no quote first: each is tried, under one
idempotency key and one chain, until one pays. A refusal by your policy, or a decline where nothing moved, is its
receipt, then the next option; it stops at the first that pays, or when money may have moved; an option the
merchant doesn't take is only logged. So under the key, verify sees one settled at most. Offline, against the stub
sellers and an in-memory Issuing."""

import asyncio
import logging

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")
pytest.importorskip("mpp", reason="install with: uv run --group rails ...")
stripe = pytest.importorskip("stripe", reason="install with: uv run --group rails ...")

from eth_account import Account  # noqa: E402
from support.mpp_seller import StubMppSeller, payer  # noqa: E402
from support.stripe_issuing import FakeIssuing  # noqa: E402
from support.values import present  # noqa: E402
from x402 import x402ClientSync  # noqa: E402
from x402.mechanisms.evm.exact import register_exact_evm_client  # noqa: E402
from x402.mechanisms.evm.signers import EthAccountSigner  # noqa: E402

from linkhash import provo  # noqa: E402
from linkhash.provo import NO_POLICY, LocalSigner, PolicyBlocked, policy, verify  # noqa: E402
from linkhash.provo.rails import mpp, x402  # noqa: E402
from linkhash.provo.rails.card import CardChecks  # noqa: E402
from linkhash.provo.rails.card import stripe as card_stripe  # noqa: E402

SIGNER = LocalSigner(bytes(range(32)))


def trip(key="k1"):
    return {"agent_name": "trip-agent", "idempotency_key": key, "prev_hash": None}


@pytest.fixture
def issuing():
    return FakeIssuing()


@pytest.fixture
def mpp_seller():
    s = StubMppSeller()
    yield s
    s.close()


def clients(issuing, policy=NO_POLICY):
    c = x402ClientSync()
    register_exact_evm_client(c, EthAccountSigner(Account.create()))
    return [
        x402.attach(SIGNER, c, policy=policy),
        card_stripe.attach(SIGNER, stripe.StripeClient("sk_test_x", http_client=issuing), policy=policy),
    ]


def charging(issuing, does):
    """The merchant's charge step: it charges each card as does says (FakeIssuing's script for it)."""
    handed = []

    def charge(card_id):
        handed.append(card_id)
        issuing.script = does(card_id)
        issuing.charge(card_id)

    return charge, handed


def test_a_refused_option_is_its_receipt_and_the_next_pays_under_the_same_key(seller, issuing):
    """Your policy refuses x402's price (no USDC left), so the card pays: two receipts in order, one key, linked, one
    settled. Catches the refusal left off the chain, the next option not tried, or a second key."""
    budget = policy(policy_id="trip", budget={"USDC": "0.001", "USD": "100"}, receipts=[])
    rails = clients(issuing, budget)
    card = issuing.own_card(5000)
    charge, handed = charging(issuing, lambda c: "captured")
    p = provo.pay(seller.url, rails=rails, options=["x402", provo.card(card, charge=charge)], **trip())
    first, second = (r.to_dict() for r in p.receipts)
    assert [first["outcome"]["status"], second["outcome"]["status"]] == ["policy_blocked", "settled"]
    assert first["idempotencyKey"] == second["idempotencyKey"] == "k1"
    assert second["prevReceiptHash"] == first["receiptHash"]  # linked, in order
    assert p.rail == "card" and p.receipt is p.receipts[-1] and handed == [card] and seller.paid == 0
    report = verify([first, second], [SIGNER.public_key()], checks=[CardChecks()])
    assert report.ok and report.statuses == {"policy_blocked": 1, "settled": 1}


def test_a_decline_moves_on_but_a_payment_that_may_still_settle_stops_the_call(seller, issuing):
    """A card declined with nothing charged moves on to the next; one authorized and not yet captured (pending) may
    still be paid, so nothing after it is tried. Catches a second purchase while the first may settle."""
    rails = clients(issuing)
    declined, held, spare = issuing.own_card(5000), issuing.own_card(5000), issuing.own_card(5000)
    scripts = {declined: "declined:insufficient_funds", held: "authorized", spare: "captured"}
    charge, handed = charging(issuing, scripts.get)
    options = [provo.card(c, charge=charge) for c in (declined, spare)]
    p = provo.pay(seller.url, rails=rails, options=options, **trip("k1"))
    assert [r.status for r in p.receipts] == ["failed", "settled"] and handed == [declined, spare]
    handed.clear()
    options = [provo.card(c, charge=charge) for c in (held, spare)]
    p = provo.pay(seller.url, rails=rails, options=options, **trip("k2"))
    assert [r.status for r in p.receipts] == ["pending"] and handed == [held]  # the spare is never handed over


def test_every_option_refused_raises_the_last_refusal_with_every_receipt(seller, issuing):
    """Your policy refuses each option: pay() raises PolicyBlocked, and e.payment holds every refusal, in order, to
    save. Catches the earlier refusals lost, or a refused option paid anyway."""
    budget = policy(policy_id="trip", budget={"USDC": "0.001", "USD": "1"}, receipts=[])
    rails = clients(issuing, budget)
    card = issuing.own_card(5000)  # a 50 USD limit, over the 1 USD budget
    charge, handed = charging(issuing, lambda c: "captured")
    with pytest.raises(PolicyBlocked) as refused:
        provo.pay(seller.url, rails=rails, options=["x402", provo.card(card, charge=charge)], **trip())
    assert [r.status for r in present(refused.value.payment).receipts] == ["policy_blocked", "policy_blocked"]
    assert handed == [] and seller.paid == 0


def test_an_option_the_merchant_doesn_t_take_is_only_logged(seller, issuing, caplog):
    """The seller's 402 names x402 only: an MPP option before it is passed over, with a log line saying why, and no
    receipt. Catches a receipt for an option never tried, or one passed over silently."""
    c = x402ClientSync()
    register_exact_evm_client(c, EthAccountSigner(Account.create()))
    rails = [x402.attach(SIGNER, c, policy=NO_POLICY), mpp.attach(SIGNER, [payer()], policy=NO_POLICY)]
    async_only = pytest.raises(TypeError, match="sync")  # MPP's client is async: a sync pay() can't use it
    with caplog.at_level(logging.INFO, logger="linkhash.provo"), async_only:
        provo.pay(seller.url, rails=rails, options=["mpp", "x402"], **trip())

    async def both():
        from x402 import x402Client

        ac = x402Client()
        register_exact_evm_client(ac, EthAccountSigner(Account.create()))
        mine = [mpp.attach(SIGNER, [payer()], policy=NO_POLICY), x402.attach(SIGNER, ac, policy=NO_POLICY)]
        return await provo.apay(seller.url, rails=mine, options=["mpp", "x402"], **trip("k2"))

    with caplog.at_level(logging.INFO, logger="linkhash.provo"):
        p = asyncio.run(both())
    assert p.rail == "x402" and [r.status for r in p.receipts] == ["settled"]
    said = [r.getMessage() for r in caplog.records if "isn't taken" in r.getMessage()]
    assert said and "mpp" in said[0] and "doesn't name it" in said[0]


@pytest.mark.parametrize(
    "push, attempts", [(True, 1), (False, 2)], ids=["push: the money moved, so stop", "pull: nothing moved, go on"]
)
def test_a_refusal_after_the_money_moved_ends_the_call(mpp_seller, push, attempts):
    """MPP's push mode: the seller refused after the transfer moved (failed · credential_invalid, counted as spent),
    so the next option isn't tried; in pull mode nothing moved, so it is. Catches a second payment after a first that
    paid the seller."""
    mpp_seller.mode = "forbidden"  # it refuses each credential
    http = mpp.attach(SIGNER, [payer(push=push)], policy=NO_POLICY)

    async def go():
        try:
            return await provo.apay(mpp_seller.url, rails=[http], options=["mpp", "mpp"], **trip())
        except PolicyBlocked as e:  # not expected: nothing refuses it before signing
            raise AssertionError(e) from e

    p = asyncio.run(go())
    assert [r.status for r in p.receipts] == ["failed"] * attempts and not p.ok
