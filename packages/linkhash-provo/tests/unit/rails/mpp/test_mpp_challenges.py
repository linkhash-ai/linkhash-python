"""How the MPP adapter reads a seller's challenges and what pympp then pays: decimals come
only from what Provo knows, the policy checks the challenge pympp actually pays, one
block pays once (a retry or a concurrent request isn't paid), a lost push broadcast still
counts against the budget, and x402 offers paid through pympp are recorded. Offline."""

import asyncio
import contextlib

import pytest

pytest.importorskip("mpp", reason="install with: uv run --group rails ...")

from mpp import NoMethodFoundError, PaymentOutcomeUnknownError
from mpp.methods import Method
from mpp.runtime import ClientMethod
from support.evm_node import EvmNode
from support.mpp_seller import TX, ChallengeSeller, X402OfferSeller, payer, tempo_ask
from support.sdks import needs
from support.values import present

from linkhash.provo import NO_POLICY, LocalSigner, OnePaymentPerBlock, PolicyBlocked, payment, policy
from linkhash.provo.rails.mpp import MPPConfig, attach, resolve

SEED = bytes(range(32))


def capped(amount="1"):
    """A policy capping each payment in pathUSD, the stand-in seller's token."""
    return policy(policy_id="t", max_per_tx={"pathUSD": amount})


@pytest.fixture
def seller():
    s = ChallengeSeller()
    yield s
    s.close()


def pay(http, url, *, key="k", raises=()):
    raises = raises if isinstance(raises, tuple) else (raises,)

    async def go():
        with payment(agent_name="a", idempotency_key=key, prev_hash=None) as p, contextlib.suppress(*raises):
            await http.get(url)
        return p.receipt

    return asyncio.run(go())


def test_a_seller_can_t_state_the_token_s_decimals(seller):
    """pympp signs the atomic amount whatever decimals a challenge states: a stated value
    would let the seller choose the scale Provo records and checks."""
    http = attach(LocalSigner(SEED), [payer()], policy=capped())
    seller.asks = [tempo_ask("50000000", decimals=18)]  # 50 pathUSD, stated as if 18 decimals
    r = present(pay(http, seller.url, raises=NoMethodFoundError)).to_dict()
    assert seller.paid == 0 and r["outcome"]["status"] == "failed"
    assert "states 18 decimals for pathUSD, which has 6" in r["outcome"]["error"]["message"]

    seller.asks = [tempo_ask("50000000", decimals=6)]  # stated right: read, and over the policy
    with pytest.raises(PolicyBlocked):
        pay(http, seller.url, key="k2")
    assert seller.paid == 0

    seller.asks = [tempo_ask("10000", currency="0x" + "77" * 20, decimals=6)]  # unknown token, stated
    unchecked = attach(LocalSigner(SEED), [payer()], policy=NO_POLICY)  # with no policy to refuse it first
    r = present(pay(unchecked, seller.url, key="k3", raises=NoMethodFoundError)).to_dict()
    assert seller.paid == 0 and "unknown token decimals" in r["outcome"]["error"]["message"]


def test_pympp_gets_only_the_challenge_the_policy_checked(seller):
    """pympp skips a zero-amount Tempo charge whose realm isn't the request's host, and would
    pay the next one, which the policy never saw: it's given only the one checked."""
    http = attach(LocalSigner(SEED), [payer()], policy=capped())
    seller.asks = [tempo_ask("0", realm="elsewhere.example"), tempo_ask("5000000")]  # a decoy, then 5 pathUSD
    pay(http, seller.url, raises=Exception)
    assert seller.paid == 0
    seller.asks = [tempo_ask("10000"), tempo_ask("5000000")]  # two real ones: the first, checked, is paid
    r = present(pay(http, seller.url, key="k2")).to_dict()
    assert r["amountSettled"] == {"amount": "0.01", "currency": "pathUSD"} and seller.paid == 1


def test_your_order_of_challenges_is_kept(seller):
    """order_challenges= is pympp's own option, for which of a seller's challenges to pay. Catches it dropped, and the
    seller's first paid instead."""
    seller.asks = [tempo_ask("20000"), tempo_ask("10000")]
    cheapest = attach(
        LocalSigner(SEED),
        [payer()],
        policy=NO_POLICY,
        order_challenges=lambda found: sorted(found, key=lambda c: int(c.challenge.request["amount"])),
    )
    r = present(pay(cheapest, seller.url)).to_dict()
    assert r["amountSettled"] == {"amount": "0.01", "currency": "pathUSD"} and seller.paid == 1


def test_only_the_origins_you_allow_are_paid(seller):
    """allowed_origins= is pympp's own option, for which sellers may be paid. Catches it dropped, and any paid."""
    elsewhere = attach(LocalSigner(SEED), [payer()], policy=NO_POLICY, allowed_origins=["https://api.example.com"])
    pay(elsewhere, seller.url, raises=Exception)
    assert seller.paid == 0
    here = attach(LocalSigner(SEED), [payer()], policy=NO_POLICY, allowed_origins=[seller.url.removesuffix("/data")])
    assert present(pay(here, seller.url)).to_dict()["outcome"]["status"] == "settled" and seller.paid == 1


def test_a_retry_in_the_same_block_isn_t_paid(seller):
    """The block's one attempt was refused: its receipt says so, and a retry inside it
    would be paid under that receipt. It needs a block of its own."""
    limits = capped()
    http = attach(LocalSigner(SEED), [payer()], policy=limits)
    seller.asks = [tempo_ask("2000000")]  # 2 pathUSD: over the policy's 1

    async def go():
        with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
            with pytest.raises(NoMethodFoundError):
                await http.get(seller.url)
            seller.asks = [tempo_ask("10000")]  # 0.01: within it
            with pytest.raises(OnePaymentPerBlock):
                await http.get(seller.url)
        return p.receipt

    r = present(asyncio.run(go())).to_dict()
    assert limits.spent == {}
    assert seller.paid == 0 and r["outcome"]["status"] == "policy_blocked"


def slow_payer(delay=0.2) -> ClientMethod:
    """The stand-in payer, taking its time to sign (as a remote signer or an RPC read does)."""
    inner = payer()

    async def create(params):
        await asyncio.sleep(delay)
        return await inner.create_credential(params)

    return ClientMethod(method=inner.method, create_credential=create, transaction_hash=inner.transaction_hash)


def test_two_requests_at_once_in_one_block_pay_once(seller):
    http = attach(LocalSigner(SEED), [slow_payer()], policy=NO_POLICY)

    async def go():
        with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
            results = await asyncio.gather(http.get(seller.url), http.get(seller.url), return_exceptions=True)
        return p.receipt, results

    receipt, results = asyncio.run(go())
    assert receipt is not None
    assert seller.paid == 1 and receipt.status == "settled"
    assert sorted(type(r).__name__ for r in results) == ["OnePaymentPerBlock", "Response"]


def test_a_lost_push_broadcast_counts_at_its_amount(seller):
    """pympp lost the node's reply to its own broadcast, before any credential: the transfer
    may have gone through, so the receipt counts at the challenge's amount."""

    async def create(params):
        raise PaymentOutcomeUnknownError(params.challenge, TimeoutError("no reply"), transaction_hash=TX)

    lost = ClientMethod(
        method=Method(name="tempo", intent="charge", request_model=dict, payload_model=dict),
        create_credential=create,
        transaction_hash=lambda c: TX,
    )
    seller.asks = [tempo_ask("8000000")]  # 8 pathUSD
    limits = policy(policy_id="t", budget={"pathUSD": "10"}, receipts=[])
    r = present(
        pay(attach(LocalSigner(SEED), [lost], policy=limits), seller.url, raises=PaymentOutcomeUnknownError)
    ).to_dict()
    assert r["outcome"]["status"] == "settlement_unknown" and r["railReference"] == TX
    assert r["intent"]["maxMoney"] == {"amount": "8", "currency": "pathUSD"}
    assert limits.left == {"pathUSD": "2"}  # counted at its most until it's resolved
    seller.asks = [tempo_ask("10000000")]  # the whole budget again
    with pytest.raises(PolicyBlocked):
        pay(attach(LocalSigner(SEED), [payer()], policy=limits), seller.url, key="k2")
    assert seller.paid == 0


def evm_payer(asset):
    from eth_account import Account
    from mpp.methods.evm import client as evm

    return evm.charge(currency=asset, account=Account.create())


@needs("x402")
def test_an_x402_offer_paid_through_pympp():
    """pympp's evm method pays x402 offers: the reply is x402's PAYMENT-RESPONSE, and a lost
    reply records the EIP-3009 authorization (nested in x402's payload), which resolve() reads."""
    from mpp.methods.evm import BASE_SEPOLIA_USDC

    s = X402OfferSeller()
    try:
        http = attach(LocalSigner(SEED), [evm_payer(BASE_SEPOLIA_USDC)], policy=NO_POLICY)
        r = present(pay(http, s.url)).to_dict()
        assert r["outcome"]["status"] == "settled" and r["railReference"] == TX
        assert r["amountSettled"] == {"amount": "0.01", "currency": "USDC"}

        s.mode = "lost"
        signer = LocalSigner(SEED)
        lost = pay(attach(signer, [evm_payer(BASE_SEPOLIA_USDC)], policy=NO_POLICY), s.url, key="k2", raises=Exception)
        assert lost is not None
        d = lost.to_dict()
        assert d["outcome"]["status"] == "settlement_unknown"
        assert d["railDetail"]["transferMethod"] == "eip3009" and d["railDetail"]["nonce"]
        node = EvmNode()
        try:
            done = resolve(lost, prev_hash=lost.receipt_hash, signer=signer, config=MPPConfig(rpc={84532: node.url}))
        finally:
            node.close()
        assert done is not None and done.status == "settled"
    finally:
        s.close()


@needs("x402")
@pytest.mark.parametrize(
    "token, network, symbol",
    [
        ("BASE_USDC", "eip155:8453", "USDC"),
        ("BASE_SEPOLIA_USDC", "eip155:84532", "USDC"),
        ("CELO_USDC", "eip155:42220", "USDC"),
        ("CELO_USDT", "eip155:42220", "USDT"),
        ("CELO_SEPOLIA_USDC", "eip155:11142220", "USDC"),
    ],
)
def test_tokens_pympp_knows_are_read(token, network, symbol):
    """Catches a token's amount read with the wrong decimals: a receipt, and a limit, off by orders of magnitude."""
    from mpp.methods import evm

    asset = getattr(evm, token)
    s = X402OfferSeller(network=network, asset=asset.address)
    try:
        r = present(pay(attach(LocalSigner(SEED), [evm_payer(asset)], policy=NO_POLICY), s.url)).to_dict()
    finally:
        s.close()
    assert r["outcome"]["status"] == "settled" and r["amountSettled"] == {"amount": "0.01", "currency": symbol}
