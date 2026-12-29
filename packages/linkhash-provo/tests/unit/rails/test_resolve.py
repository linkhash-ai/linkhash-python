"""resolve() on the checkout and card rails: it signs a new receipt under the agent's key, so it takes only a receipt
that key signed, unedited and still open, and it says a payment ended only once the merchant or the issuer does. Each
rail's own endings are in its own tests. Offline, against in-memory merchants and issuers."""

import copy

import pytest

httpx = pytest.importorskip("httpx", reason="install with: uv run --group rails ...")

from support.checkout_shop import COMPLETE, Shop  # noqa: E402
from support.sdks import CHECKOUT_RAILS, needs  # noqa: E402
from support.values import present  # noqa: E402

from linkhash.provo import NO_POLICY, LocalSigner, payment  # noqa: E402
from linkhash.provo.rails import acp, ucp  # noqa: E402

SIGNER = LocalSigner(bytes(range(32)))
OTHER = LocalSigner(bytes(range(1, 33)))
BLOCK = {"agent_name": "trip-agent", "idempotency_key": "k", "prev_hash": None}
RAILS = [*CHECKOUT_RAILS, pytest.param("card", id="card", marks=needs("stripe"))]


def checkout(rail, *, ends):
    """(a checkout's receipt, how to resolve one, the shop): settled, or unknown (a 503) when it doesn't end."""
    shop, mod = Shop(rail, {"c": {"total": 1000, "merchant": "m"}}), {"acp": acp, "ucp": ucp}[rail]
    shop.complete_with = 200 if ends else 503
    http = shop.client(mod.attach, SIGNER)
    with payment(**BLOCK) as p:
        http.get(f"/{shop.path}/c")
        http.post(f"/{shop.path}/c/complete", json=COMPLETE[rail])

    def resolve(r, signer=SIGNER):
        return mod.resolve(r, prev_hash=r["receiptHash"], signer=signer, http=http)

    return present(p.receipt).to_dict(), resolve, shop


def card(*, ends):
    """(a card purchase's receipt, how to resolve one, its issuer): captured, or only authorized."""
    import stripe
    from support.stripe_issuing import FakeIssuing

    from linkhash.provo.rails.card import stripe as card_stripe

    issuing = FakeIssuing()
    issuing.script = "captured" if ends else "authorized"
    client = stripe.StripeClient("sk_test_fake", http_client=issuing)
    card_id = issuing.own_card(200000)
    with payment(**BLOCK) as p:
        card_stripe.attach(SIGNER, client, policy=NO_POLICY).paying_with(card_id, merchant="Example Air")
        issuing.charge(card_id)

    def resolve(r, signer=SIGNER):
        return card_stripe.resolve(r, prev_hash=r["receiptHash"], signer=signer, stripe_client=client)

    return present(p.receipt).to_dict(), resolve, issuing


def finished(rail):
    """An open payment that has since been completed or captured: (its receipt, how to resolve one)."""
    if rail == "card":
        r, resolve, issuing = card(ends=False)
        (authorization,) = issuing.auths[r["railDetail"]["cardId"]]
        captured = [{"id": "ipi_1", "type": "capture", "amount": -117950}]
        authorization.update(status="closed", transactions=captured)
    else:
        r, resolve, shop = checkout(rail, ends=False)
        shop.done.add("c")
    assert r["outcome"]["status"] in ("pending", "settlement_unknown")
    return r, resolve


@pytest.mark.parametrize("rail", RAILS)
def test_an_edited_receipt_or_another_signer_s_is_never_resolved(rail):
    """Catches a new receipt signed under the agent's key from terms its key never signed: a limit raised in the
    receipt, another agent's name, or a receipt of another agent's."""
    r, resolve = finished(rail)
    raised, renamed = copy.deepcopy(r), copy.deepcopy(r)
    raised["intent"]["maxMoney"]["amount"] = "9999"
    renamed["agent"]["name"] = "another-agent"
    for edited in (raised, renamed):
        with pytest.raises(ValueError, match="was edited"):
            resolve(edited)
    with pytest.raises(ValueError, match="wasn't signed by this signer's key"):
        resolve(r, OTHER)
    done = present(resolve(r)).to_dict()  # as it was signed, by its signer
    assert done["outcome"]["status"] == "settled" and done["intent"] == r["intent"]


@pytest.mark.parametrize("rail", RAILS)
def test_a_payment_that_ended_isn_t_resolved_again(rail):
    """Catches a second settled receipt for one payment."""
    r, resolve, _ = card(ends=True) if rail == "card" else checkout(rail, ends=True)
    assert r["outcome"]["status"] == "settled" and resolve(r) is None


@pytest.mark.parametrize(
    ("rail", "status"),
    [
        ("acp", "ready_for_payment"),
        ("acp", "not_ready_for_payment"),
        ("acp", "incomplete"),
        pytest.param("ucp", "ready_for_complete", marks=needs("ucp_sdk")),
        pytest.param("ucp", "incomplete", marks=needs("ucp_sdk")),
    ],
)
def test_a_checkout_that_still_reads_as_open_isn_t_failed(rail, status):
    """Complete was answered 503, and the checkout reads as if it was never sent: the merchant may still place the
    order, so there is nothing to record yet. Catches it signed as failed, and the order then paid twice."""
    r, resolve, shop = checkout(rail, ends=False)
    assert r["outcome"]["status"] == "settlement_unknown"
    shop.reads = status
    assert resolve(r) is None
    shop.reads = None
    shop.done.add("c")
    assert present(resolve(r)).status == "settled"  # it was placed after all


@pytest.mark.parametrize("rail", CHECKOUT_RAILS)
def test_a_checkout_in_an_error_answer_settles_nothing(rail):
    """Catches an order read out of an answer that says the request failed."""
    r, _, shop = checkout(rail, ends=False)
    shop.done.add("c")

    def failing(request):
        return httpx.Response(500, json=shop(request).json())

    http = httpx.Client(transport=httpx.MockTransport(failing))
    resolve = {"acp": acp, "ucp": ucp}[rail].resolve
    assert resolve(r, prev_hash=r["receiptHash"], signer=SIGNER, http=http) is None
