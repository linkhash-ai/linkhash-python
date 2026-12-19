"""mpp.aquote, offline against the stub seller: the Challenge your methods would pay, and
what their limits say, stopped before a credential is made."""

import asyncio

import pytest

pytest.importorskip("mpp", reason="install with: uv run --group rails ...")

from support.mpp_seller import StubMppSeller, payer
from support.values import present

from linkhash.provo import NO_POLICY, LocalSigner, QuoteStatus
from linkhash.provo.rails.mpp import aquote, attach
from linkhash.provo.spec.verdicts import deciding

SEED = bytes(range(32))
PATH_USD = "0x20c0000000000000000000000000000000000000"


@pytest.fixture
def mpp_seller():
    s = StubMppSeller()
    yield s
    s.close()


def quoted(method, url):
    async def go():
        async with attach(LocalSigner(SEED), [method], policy=NO_POLICY) as http:
            return await aquote(http, url)

    return asyncio.run(go())


def test_the_challenge_is_the_offer(mpp_seller):
    q = quoted(payer(), mpp_seller.url)
    assert q.status is QuoteStatus.OFFERED and q.allowed and mpp_seller.paid == 0
    assert q.offer is not None
    assert q.offer["amount"] == {"amount": "0.01", "currency": "pathUSD"} and q.offer["rail"] == "mpp"
    assert q.verdict is None  # no mandate; pympp's limits refuse or stay silent


def test_a_tempo_method_s_own_cap_denies_it(mpp_seller):
    """Tempo checks its limits when it chooses a challenge, before the quote's stop."""
    from mpp.methods.tempo import TempoAccount
    from mpp.methods.tempo import client as tempo

    account = TempoAccount.from_key("0x" + "11" * 32)
    for cap, kind in (("1", None), ("0.000001", "deny")):
        method = tempo.charge(account=account, chain_id=42431, currency=PATH_USD, max_amount=cap, max_amount_decimals=6)
        q = quoted(method, mpp_seller.url)
        assert q.status is QuoteStatus.OFFERED and (q.verdict or {}).get("kind") == kind
    assert "limits" in present(deciding(q.verdict))["reasons"][0] and mpp_seller.paid == 0


def test_unreachable_is_unavailable():
    q = quoted(payer(), "http://127.0.0.1:9/nothing")
    assert q.error is not None
    assert q.status is QuoteStatus.UNAVAILABLE and q.error.code.value == "rail_unavailable"
