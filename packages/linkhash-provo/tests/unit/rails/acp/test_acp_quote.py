"""acp.quote / aquote: a checkout session's total, as the merchant states it now, as the
offer; closed or not ready, unavailable and why. Nothing is completed."""

import asyncio

import pytest

httpx = pytest.importorskip("httpx")

from support.acp_merchant import BASE, Merchant  # noqa: E402
from support.values import present  # noqa: E402

from linkhash.provo import NO_POLICY, LocalSigner, QuoteStatus, payment  # noqa: E402
from linkhash.provo.rails.acp import aquote, attach, quote  # noqa: E402

SEED = bytes(range(32))
PAY = {"payment_data": {"instrument": {"type": "card", "credential": {"type": "spt", "token": "t"}}}}


def shop(handler):
    return attach(
        LocalSigner(SEED), httpx.Client(base_url=BASE, transport=httpx.MockTransport(handler)), policy=NO_POLICY
    )


def test_the_session_is_the_offer_and_the_one_paid():
    m = Merchant()
    s = shop(m)
    sid = s.post("/checkout_sessions", json={}).json()["id"]
    q = quote(s, sid)
    assert q.status is QuoteStatus.OFFERED and q.verdict is None and m.completes == 0
    assert q.offer is not None
    assert q.offer["amount"] == {"amount": "899", "currency": "USD"} and q.offer["offerRef"] == sid
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        s.get(f"/checkout_sessions/{sid}")  # read it again inside the block: its total now
        s.post(f"/checkout_sessions/{sid}/complete", json=PAY)
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert r["outcome"]["status"] == "settled" and r["offer"]["offerRef"] == q.offer["offerRef"]
    assert r["offer"]["amount"] == q.offer["amount"]


@pytest.mark.parametrize(
    "state, code, why",
    [
        ("canceled", "counterparty_rejected", "open a new one"),
        ("completed", "counterparty_rejected", "open a new one"),
        ("not_ready_for_payment", "validation_failed", "isn't ready"),
    ],
)
def test_a_session_that_cant_be_paid_now_is_unavailable(state, code, why):
    m = Merchant()
    m.state = state
    q = quote(shop(m), "cs_1")
    assert q.error is not None
    assert q.status is QuoteStatus.UNAVAILABLE and q.error.code.value == code and why in q.error.message


def test_no_total_a_refusal_and_no_reply():
    no_total = shop(lambda r: httpx.Response(200, json={"id": "cs_1", "status": "ready_for_payment"}))
    assert "no total" in present(present(quote(no_total, "cs_1").error).message)
    gone = quote(shop(lambda r: httpx.Response(404, json={})), "cs_9")
    assert gone.error is not None
    assert gone.status is QuoteStatus.UNAVAILABLE and gone.error.code.value == "counterparty_rejected"

    def down(request):
        raise httpx.ConnectError("no route", request=request)

    q = quote(shop(down), "cs_1")
    assert q.error is not None
    assert q.status is QuoteStatus.UNAVAILABLE and q.error.code.value == "rail_unavailable"


def test_aquote_offers_a_checkout_from_asyncio():
    http = attach(
        LocalSigner(SEED), httpx.AsyncClient(base_url=BASE, transport=httpx.MockTransport(Merchant())), policy=NO_POLICY
    )
    assert asyncio.run(aquote(http, "cs_1")).status is QuoteStatus.OFFERED
