"""ucp.quote / aquote: a checkout's total, as the business states it now, as the offer."""

import asyncio

import pytest

pytest.importorskip("ucp_sdk", reason="install with: uv run --group rails ...")
httpx = pytest.importorskip("httpx")

from support.ucp_business import BASE, UCP_AGENT, Business  # noqa: E402

from linkhash.provo import NO_POLICY, LocalSigner, QuoteStatus  # noqa: E402
from linkhash.provo.rails.ucp import aquote, attach, quote  # noqa: E402

SEED = bytes(range(32))


def shop(b, cls=httpx.Client):
    return attach(
        LocalSigner(SEED), cls(base_url=BASE, headers=UCP_AGENT, transport=httpx.MockTransport(b)), policy=NO_POLICY
    )


def test_the_checkout_is_the_offer():
    b = Business()
    s = shop(b)
    cid = s.post("/checkout-sessions", json={}).json()["id"]
    q = quote(s, cid)
    assert q.offer is not None
    assert q.status is QuoteStatus.OFFERED and q.offer["offerRef"] == cid and b.completes == 0
    assert q.offer["amount"] == {"amount": "899", "currency": "USD"} and q.offer["rail"] == "ucp"
    assert asyncio.run(aquote(shop(b, httpx.AsyncClient), cid)).status is QuoteStatus.OFFERED


@pytest.mark.parametrize("state, code", [("canceled", "counterparty_rejected"), ("incomplete", "validation_failed")])
def test_a_checkout_that_cant_be_paid_now_is_unavailable(state, code):
    b = Business()
    b.state = state
    q = quote(shop(b), "chk_1")
    assert q.error is not None
    assert q.status is QuoteStatus.UNAVAILABLE and q.error.code.value == code
