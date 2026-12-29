"""MPP payments through a vault, paid for real against stand-ins (the seller, the policy engine, the vault, Tempo's
node): what is signed for each method is checked by the vault before the seller is sent it, and one it refuses, or that
the policy refuses, pays nothing."""

import asyncio
import contextlib
import math

import pytest

pytest.importorskip("pytempo", reason="install with: uv run --group mpp ...")
pytest.importorskip("eth_account", reason="install with: uv run --group x402 ...")

from eth_account import Account
from linkhash.core.decision_tokens import read
from mpp.methods.evm import BASE_SEPOLIA_USDC
from mpp.methods.evm import client as evm
from mpp.methods.stripe import client as stripe
from mpp.methods.tempo import TempoAccount
from mpp.methods.tempo import client as tempo
from support.mpp_seller import ChallengeSeller, StubMppSeller, X402OfferSeller
from support.mpp_session import CHAIN, TempoNode
from support.mpp_vault import MppVault
from support.policy_engine_stand_in import PolicyEngine
from support.sdks import needs
from support.values import present

from linkhash.provo import LocalSigner, payment, policy, vault
from linkhash.provo.rails import mpp

SIGNER = LocalSigner(bytes(range(32)))
OWN_KEY = "0x" + "4b" * 32  # an agent's that keeps its key
STRIPE = {
    "realm": "127.0.0.1",
    "method": "stripe",
    "intent": "charge",
    "request": {
        "amount": "1200",
        "currency": "usd",
        "methodDetails": {"networkId": "profile_1", "paymentMethodTypes": ["card"]},
    },
}


@pytest.fixture
def engine():
    e = PolicyEngine(receipt_key=SIGNER, instruments={"wallet": {"rails": ["mpp"], "reference": None}})
    yield e
    e.close()


@pytest.fixture
def limits(engine, tmp_path):
    return policy(
        url=engine.url,
        enrollment_token=engine.token(),
        instance_key=tmp_path / "instance.json",
        instrument="wallet",
    )


@pytest.fixture
def stand_in():
    v = MppVault()
    yield v
    v.close()


@pytest.fixture
def node():
    n = TempoNode()
    yield n
    n.close()


def _stripe_seller():
    seller = ChallengeSeller()
    seller.asks = [STRIPE]
    return seller


@pytest.fixture(params=["tempo", "tempo, the agent's own key", pytest.param("evm", marks=needs("x402")), "stripe"])
def shop(request, limits, stand_in, node):
    """(the method, its seller, a client that pays it through the vault)"""
    held = vault(url=stand_in.url, policy=limits, instrument="wallet")
    if request.param == "tempo":
        seller = StubMppSeller()
        account = held.tempo_account()
        method = tempo.charge(account=account, rpc_url=node.url, chain_id=CHAIN)  # pyright: ignore[reportArgumentType]
    elif request.param == "evm":
        seller = X402OfferSeller()
        method = evm.charge(currency=BASE_SEPOLIA_USDC, account=held.mpp_evm_account())
    elif request.param == "stripe":
        seller = _stripe_seller()
        method = stripe.charge(create_token=held.mpp_stripe_token("pm_1"), payment_method="pm_1")
    else:
        stand_in.own.add(Account.from_key(OWN_KEY).address)
        held = vault(countersign_url=stand_in.url, policy=limits)
        seller = StubMppSeller()
        method = tempo.charge(account=TempoAccount.from_key(OWN_KEY), rpc_url=node.url, chain_id=CHAIN)
    yield request.param, seller, mpp.attach(SIGNER, [method], policy=limits, vault=held)
    seller.close()


def pay(shop, key: str) -> dict:
    """The receipt of one payment, whatever became of it."""
    _, seller, http = shop

    async def go():
        with payment(agent_name="a", idempotency_key=key, prev_hash=None) as p, contextlib.suppress(Exception):
            await http.get(seller.url)  # one refused raises, and its receipt says so
        return present(p.receipt).to_dict()

    return asyncio.run(go())


def test_what_is_signed_is_checked_by_the_vault_before_the_seller_is_sent_it(shop, stand_in):
    """Catches a payment sent that the vault never saw signed, and one sent though the vault refused it."""
    name, seller, _ = shop
    paid = pay(shop, "k-1")
    assert paid["outcome"]["status"] == "settled" and seller.paid == 1, paid["outcome"]
    [checked] = stand_in.checked
    if name == "tempo, the agent's own key":
        assert stand_in.authorized == []
    else:
        [authorized] = stand_in.authorized
        assert authorized["token"] == checked["token"] == paid["verdict"]["decisions"][-1]["decisionToken"]
    stand_in.checks = "refused"
    refused = pay(shop, "k-2")
    assert len(stand_in.checked) == 2 and seller.paid == 1
    assert refused["outcome"]["status"] == "failed" and refused["amountSettled"] is None


def test_a_payment_the_policy_refuses_is_never_put_to_the_vault(shop, stand_in, engine):
    """Catches a signature made for a payment before anything decided it."""
    engine.refuse = "per_payment_cap"
    assert pay(shop, "k-1")["outcome"]["status"] == "policy_blocked"
    assert shop[1].paid == 0 and stand_in.authorized == stand_in.checked == []


@pytest.mark.parametrize("shop", ["stripe"], indirect=True)
def test_a_stripe_token_ends_with_the_approval(shop, stand_in):
    """The challenge leaves decades; the engine's allow says until when. Catches a token that can still be charged after
    its approval isn't good. Stripe takes whole minutes: at most one more."""
    pay(shop, "k-1")
    [asked] = stand_in.authorized
    until = read(asked["token"])[1]["validUntil"]
    assert asked["fields"]["usage_limits"]["expires_at"] == math.ceil(until / 60) * 60
