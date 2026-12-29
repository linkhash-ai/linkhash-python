"""Options that pay in different ways in one options= list, with rails from provo.setup(): MPP, whose clients are
async, beside a card, whose issuers' are sync. pay() goes through them in order as any others, and quote() prices MPP
too. What a call can't pay is refused before anything is asked or signed, so no receipt is ever made and then lost.
Offline: pympp's own seller, a stand-in Tempo node, an x402 stub seller and an in-memory Issuing over HTTP."""

import asyncio

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")
pytest.importorskip("mpp", reason="install with: uv run --group rails ...")
pytest.importorskip("stripe", reason="install with: uv run --group rails ...")

import httpx
import stripe
from support.checkout_shop import COMPLETE, Shop
from support.issuer_servers import stripe_server
from support.mpp_seller import StubMppSeller, payer
from support.mpp_session import TempoNode
from support.receipt_store import MemoryStore
from support.served import served
from support.servers import stop
from support.stripe_issuing import FakeIssuing
from support.values import present
from support.x402_seller import NET

from linkhash import provo
from linkhash.provo import NO_POLICY, LocalSigner, verify
from linkhash.provo.rails import acp, mpp

SIGNER = LocalSigner(bytes(range(32)))
PAID = {"idempotency_key": "k1", "prev_hash": None}


@pytest.fixture
def mpp_seller():
    s = StubMppSeller()
    yield s
    s.close()


@pytest.fixture
def issuing():
    return FakeIssuing()


@pytest.fixture
def rails(issuing, monkeypatch):
    node, api = TempoNode(), stripe_server(issuing)
    monkeypatch.setenv("PAYER", "0x" + "4c" * 32)
    monkeypatch.setenv("STRIPE", "sk_test_x")
    config = {
        "agent": {"name": "trip-agent"},
        "preferred_rails": ["x402", "mpp"],
        "x402": {"networks": [{"network": NET, "payer_key": {"env": "PAYER"}}]},
        "mpp": {
            "tempo": [
                {
                    "chain_id": 42431,
                    "payer_key": {"env": "PAYER"},
                    "token_address": "0x20c0000000000000000000000000000000000000",
                    "rpc_url": node.url,
                }
            ]
        },
        "acp": {},
        "stripe": {"secret_key": {"env": "STRIPE"}, "base_url": api.url, "issuing": {}},
    }
    yield provo.setup(config, policy=NO_POLICY, signer=SIGNER)
    node.close()
    api.close()


def card(issuing, does):
    issuing.script = does
    return provo.card(issuing.own_card(5000), charge=issuing.charge)


def paid(p) -> list[tuple[str, str]]:
    rows = [r.to_dict() for r in p.receipts]
    assert verify(rows, [SIGNER.public_key()]).ok
    return [(r["railDetail"]["rail"], r["outcome"]["status"]) for r in rows]


def test_mpp_before_a_card_is_paid_over_mpp(rails, issuing, mpp_seller):
    p = provo.pay(mpp_seller.url, rails=rails, options=["mpp", card(issuing, "captured")], **PAID)
    assert paid(p) == [("mpp", "settled")] and mpp_seller.paid == 1 and p.ok


def test_mpp_after_a_card_that_was_declined_is_paid_in_the_same_chain(rails, issuing, mpp_seller):
    """Catches the declined card's signed receipt lost to an error about MPP's clients."""
    p = provo.pay(mpp_seller.url, rails=rails, options=[card(issuing, "declined:insufficient_funds"), "mpp"], **PAID)
    assert paid(p) == [("card", "failed"), ("mpp", "settled")] and mpp_seller.paid == 1


def test_a_card_after_an_mpp_payment_refused_pays_in_the_same_chain(rails, issuing, mpp_seller):
    mpp_seller.mode = "forbidden"
    p = provo.pay(mpp_seller.url, rails=rails, options=["x402", "mpp", card(issuing, "captured")], **PAID)
    assert paid(p) == [("mpp", "failed"), ("card", "settled")]  # the seller takes no x402: passed over


def test_a_quote_prices_mpp_beside_a_card_and_on_its_own(rails, issuing, mpp_seller):
    """Catches quote() saying a seller that takes MPP alone can't be paid, which pay() then pays."""
    for options in (None, "mpp", ["mpp", card(issuing, "captured")]):
        q = provo.quote(mpp_seller.url, rails=rails, options=options)
        assert q.payable and q.offer is not None and q.offer["rail"] == "mpp", (options, q)
    assert mpp_seller.paid == 0
    p = provo.pay(provo.quote(mpp_seller.url, rails=rails), rails=rails, **PAID)
    assert paid(p) == [("mpp", "settled")]


def test_apay_given_a_card_asks_the_merchant_nothing(rails, issuing, mpp_seller):
    """Catches the refusal of a card coming only at its turn, after MPP's receipt was signed."""
    mpp_seller.mode = "forbidden"
    with pytest.raises(TypeError, match="a card's adapter is sync"):
        asyncio.run(provo.apay(mpp_seller.url, rails=rails, options=["mpp", card(issuing, "captured")], **PAID))
    assert mpp_seller.challenges == 0


def test_an_error_that_ends_the_call_carries_the_receipts_made_before_it(rails, issuing, mpp_seller):
    """The cards of a list are read from their issuer when their turn comes. Catches the receipt of the option tried
    before lost when the issuer can't be asked: it is signed, and the chain goes on from it."""
    mpp_seller.mode = "forbidden"
    cards = provo.card(["ic_gone", "ic_gone_too"], charge=issuing.charge)
    with pytest.raises(stripe.APIConnectionError) as stopped:
        provo.pay(mpp_seller.url, rails=rails, options=["mpp", cards], **PAID)
    assert paid(getattr(stopped.value, "payment", None)) == [("mpp", "failed")]


@pytest.fixture
def two_checkouts(rails):
    """pay() or apay() over two of a shop's checkouts: the first is declined, and the second's credential step raises
    `error`, the same object in each call, as a failed Future's result() does. Returns the error and its store."""
    shop = Shop("acp", {n: {"total": 1000, "merchant": "shop"} for n in ("first", "second")})
    shop.complete_with = 400
    url, server = served(shop, "https://shop.example")
    store = MemoryStore()

    def gone(error):
        def step(_):
            raise error

        return step

    def call(error, key, *, awaited, only_second=False):
        good = COMPLETE["acp"]["payment_data"]
        options = [
            provo.acp(checkout="first", credential=lambda _: good),
            provo.acp(checkout="second", credential=gone(error)),
        ]
        given = {"rails": rails, "options": options[only_second:], "idempotency_key": key, "store": store}
        with pytest.raises(ValueError, match="no wallet configured") as stopped:
            asyncio.run(provo.apay(url, **given)) if awaited else provo.pay(url, **given)
        return stopped.value

    call.url = url  # pyright: ignore[reportFunctionMemberAccess]
    yield call, store
    stop(server)


@pytest.mark.parametrize("awaited", [False, True])
def test_an_error_raised_again_by_a_later_call_carries_that_call_s_receipts(two_checkouts, awaited):
    """Catches the first call's receipts carried a second time in place of the second's, and stored twice."""
    call, store = two_checkouts
    error = ValueError("no wallet configured")
    for key in ("k1", "k2"):
        call(error, key, awaited=awaited)
        assert {r.to_dict()["idempotencyKey"] for r in present(getattr(error, "payment", None)).receipts} == {key}
    kept = store.kept()
    assert sorted({r["idempotencyKey"] for r in kept}) == ["k1", "k2"]
    assert len({r["receiptId"] for r in kept}) == len(kept) and verify(kept, [SIGNER.public_key()]).ok


@pytest.mark.parametrize("awaited", [False, True])
def test_an_error_raised_again_by_a_call_that_made_no_receipt_carries_none(two_checkouts, awaited):
    """Catches an earlier call's receipts carried by, and stored for, a later one that tried nothing."""
    call, store = two_checkouts
    error = ValueError("no wallet configured")
    call(error, "k1", awaited=awaited)
    before = store.kept()
    call(error, "k2", awaited=awaited, only_second=True)
    assert getattr(error, "payment", None) is None and store.kept() == before


@pytest.mark.parametrize("awaited", [False, True])
def test_an_error_with_a_payment_of_its_own_loses_no_receipt(two_checkouts, awaited):
    """Catches an app's own `payment` on its error taken for Provo's: the receipts lost, and another error raised."""
    call, store = two_checkouts
    error = ValueError("no wallet configured")
    error.payment = {"id": 7}  # pyright: ignore[reportAttributeAccessIssue]
    call(error, "k1", awaited=awaited)
    carried = getattr(error, "payment", None)
    assert [r.receipt_id for r in present(carried).receipts] == [r["receiptId"] for r in store.kept()] != []


@pytest.mark.parametrize("awaited", [False, True])
def test_a_payment_made_inside_a_credential_step_keeps_its_receipts_on_its_error(two_checkouts, rails, awaited):
    """A step that itself pays, and fails: the outer call made no receipt, so the error still carries the inner's."""
    call, store = two_checkouts
    inner = {}

    def pays_first(_):
        error = call(ValueError("no wallet configured"), "inner", awaited=False)
        inner["receipts"] = [r.receipt_id for r in error.payment.receipts]
        raise error

    options = [provo.acp(checkout="second", credential=pays_first)]
    given = {"rails": rails, "options": options, "idempotency_key": "outer", "store": store}
    with pytest.raises(ValueError, match="no wallet configured") as stopped:
        asyncio.run(provo.apay(call.url, **given)) if awaited else provo.pay(call.url, **given)
    carried = present(getattr(stopped.value, "payment", None))
    assert [r.receipt_id for r in carried.receipts] == inner["receipts"] != []
    kept = [r["receiptId"] for r in store.kept()]
    assert kept == inner["receipts"]  # once: the inner call kept them


def test_a_client_of_the_other_kind_is_refused_before_anything_is_asked(mpp_seller):
    """Clients you attached yourself: pay() takes sync ones and apay() async ones, whatever place in the list they
    have. Catches the first option tried, and its receipt lost, before the second says its client is the wrong kind."""
    shop = Shop("acp", {"cs": {"total": 1000, "merchant": "shop"}})
    sync_shop = shop.client(acp.attach, SIGNER)
    async_shop = acp.attach(
        SIGNER,
        httpx.AsyncClient(base_url="https://shop.example", transport=httpx.MockTransport(shop)),
        policy=NO_POLICY,
    )
    async_mpp = mpp.attach(SIGNER, [payer()], policy=NO_POLICY)
    named = {**PAID, "agent_name": "a"}
    cart = provo.acp(cart={"items": []}, credential=lambda _: COMPLETE["acp"]["payment_data"])
    with pytest.raises(TypeError, match="async"):
        provo.pay("https://shop.example", rails=[sync_shop, async_mpp], options=[cart, "mpp"], **named)
    with pytest.raises(TypeError, match="async"):
        provo.pay("https://shop.example", rails=[async_shop], options=[cart], **named)
    with pytest.raises(TypeError, match="sync"):
        asyncio.run(provo.apay(mpp_seller.url, rails=[async_mpp, sync_shop], options=["mpp", cart], **named))
    assert mpp_seller.challenges == 0 and not shop.completes
