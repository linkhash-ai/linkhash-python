"""One agent, four rails, one chain: x402, MPP, ACP and a card, each paid in
its own payment() block with the same key, each receipt linked to the one
before, verified with every rail's own checks. Offline (stub sellers)."""

import asyncio

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 --group rails ...")
pytest.importorskip("mpp", reason="install with: uv run --group x402 --group rails ...")
stripe = pytest.importorskip("stripe", reason="install with: uv run --group x402 --group rails ...")

import httpx  # noqa: E402
from eth_account import Account  # noqa: E402
from support.acp_merchant import BASE, Merchant  # noqa: E402
from support.mpp_seller import StubMppSeller, payer  # noqa: E402
from support.stripe_issuing import FakeIssuing  # noqa: E402
from x402 import x402ClientSync  # noqa: E402
from x402.mechanisms.evm.exact import register_exact_evm_client  # noqa: E402
from x402.mechanisms.evm.signers import EthAccountSigner  # noqa: E402

from linkhash.provo import NO_POLICY, LocalSigner, Money, OnePaymentPerBlock, payment, verify  # noqa: E402
from linkhash.provo.rails import acp, mpp, x402  # noqa: E402
from linkhash.provo.rails.card import stripe as card  # noqa: E402

SEED = bytes(range(32))


def test_one_chain_across_four_rails(seller):
    signer = LocalSigner(SEED)
    client = x402ClientSync()
    register_exact_evm_client(client, EthAccountSigner(Account.create()))
    data = x402.attach(signer, client, policy=NO_POLICY)
    meter = mpp.attach(signer, [payer()], policy=NO_POLICY)
    merchant = Merchant()
    shop = acp.attach(signer, httpx.Client(base_url=BASE, transport=httpx.MockTransport(merchant)), policy=NO_POLICY)
    issuing = FakeIssuing()
    cards = card.attach(
        signer,
        stripe.StripeClient("sk_test_fake", http_client=issuing),
        policy=NO_POLICY,
        issuing=True,
        cardholder="ich_1",
    )
    mpp_seller = StubMppSeller()
    chain, last = [], None
    mandate = "ap2:intent:trip-sg-2026-11"
    try:
        with payment(agent_name="trip-agent", idempotency_key="trip-data-1", prev_hash=last, mandate_ref=mandate) as p:
            data.get(seller.url)
        chain.append(p.receipt)
        assert p.receipt is not None
        last = p.receipt.receipt_hash

        async def optimize():
            with payment(
                agent_name="trip-agent", idempotency_key="trip-opt-1", prev_hash=last, mandate_ref=mandate
            ) as q:
                await meter.get(mpp_seller.url)
            return q.receipt

        chain.append(asyncio.run(optimize()))
        last = chain[-1].receipt_hash

        s = shop.post("/checkout_sessions", json={}).json()
        with payment(agent_name="trip-agent", idempotency_key="trip-ticket", prev_hash=last, mandate_ref=mandate) as p:
            shop.post(f"/checkout_sessions/{s['id']}/complete", json={"payment_data": {}})
        chain.append(p.receipt)
        assert p.receipt is not None
        last = p.receipt.receipt_hash

        with payment(agent_name="trip-agent", idempotency_key="trip-flight", prev_hash=last, mandate_ref=mandate) as p:
            cards.issue(Money("1180.00", "USD"), merchant="Example Air")
        chain.append(p.receipt)
    finally:
        mpp_seller.close()

    rows = [(r.to_dict()["railDetail"]["rail"], r.status) for r in chain]
    assert rows == [("x402", "settled"), ("mpp", "settled"), ("acp", "settled"), ("card", "settled")]
    assert all(r.to_dict()["intent"]["mandateRef"] == mandate for r in chain)
    report = verify(
        [r.to_dict() for r in chain],
        [signer.public_key()],
        checks=[x402.X402Checks(), mpp.MPPChecks(), acp.ACPChecks(), card.CardChecks()],
    )
    assert report.ok and report.count == 4 and report.chains == 1, report


def test_a_second_payment_in_a_block_is_refused_on_any_rail(seller):
    signer = LocalSigner(SEED)
    merchant = Merchant()
    shop = acp.attach(signer, httpx.Client(base_url=BASE, transport=httpx.MockTransport(merchant)), policy=NO_POLICY)
    issuing = FakeIssuing()
    cards = card.attach(
        signer,
        stripe.StripeClient("sk_test_fake", http_client=issuing),
        policy=NO_POLICY,
        issuing=True,
        cardholder="ich_1",
    )
    s = shop.post("/checkout_sessions", json={}).json()
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        cards.issue(Money("10.00", "USD"))
        with pytest.raises(OnePaymentPerBlock):
            shop.post(f"/checkout_sessions/{s['id']}/complete", json={"payment_data": {}})
    assert p.receipt is not None
    assert merchant.completes == 0 and p.receipt.to_dict()["railDetail"]["rail"] == "card"
    with payment(agent_name="a", idempotency_key="k2", prev_hash=None) as p:
        shop.post(f"/checkout_sessions/{s['id']}/complete", json={"payment_data": {}})
        with pytest.raises(OnePaymentPerBlock):
            cards.issue(Money("10.00", "USD"))
    assert p.receipt is not None
    assert issuing.creates == 1 and p.receipt.status == "settled"


def test_one_policy_across_four_rails_each_currency_on_its_own(seller):
    """One policy given to every rail's client: each payment is checked before signing against what its own currency
    spent so far (nothing is converted); the one that would go over is refused, on whichever rail it falls,
    holds nothing, and the chain still verifies."""
    from linkhash.provo import PolicyBlocked, policy
    from linkhash.provo.spec.verdicts import policy_ids

    signer = LocalSigner(SEED)
    client = x402ClientSync()
    register_exact_evm_client(client, EthAccountSigner(Account.create()))
    budgets = {"USDC": "0.02", "pathUSD": "0.01", "USD": "899.50"}  # 899 fits in USD; one more dollar doesn't
    limits = policy(policy_id="trip", budget=budgets, receipts=[])  # the one policy, given to each rail's client
    data = x402.attach(signer, client, policy=limits)
    meter = mpp.attach(signer, [payer()], policy=limits)
    merchant = Merchant()
    shop = acp.attach(signer, httpx.Client(base_url=BASE, transport=httpx.MockTransport(merchant)), policy=limits)
    issuing = FakeIssuing()
    cards = card.attach(
        signer,
        stripe.StripeClient("sk_test_fake", http_client=issuing),
        policy=limits,
        issuing=True,
        cardholder="ich_1",
    )
    mpp_seller = StubMppSeller()
    chain = []

    def last():
        return chain[-1].receipt_hash if chain else None

    try:
        with payment(agent_name="trip-agent", idempotency_key="data", prev_hash=last()) as p:
            data.get(seller.url)  # 0.01 USDC
        chain.append(p.receipt)

        async def optimize():
            with payment(agent_name="trip-agent", idempotency_key="opt", prev_hash=last()) as q:
                await meter.get(mpp_seller.url)  # 0.01 pathUSD
            return q.receipt

        chain.append(asyncio.run(optimize()))

        with payment(agent_name="trip-agent", idempotency_key="ticket", prev_hash=last()) as p:
            s = shop.post("/checkout_sessions", json={}).json()  # 899 USD; inside, so its total is known
            shop.post(f"/checkout_sessions/{s['id']}/complete", json={"payment_data": {}})
        chain.append(p.receipt)
        assert limits.spent == {"USD": "899", "USDC": "0.01", "pathUSD": "0.01"}  # each currency apart

        with (
            pytest.raises(PolicyBlocked, match="budget"),
            payment(agent_name="trip-agent", idempotency_key="snack", prev_hash=last()) as p,
        ):
            cards.issue(Money("1.00", "USD"), merchant="Example Air")  # 900 > 899.50
        chain.append(p.receipt)
        assert issuing.creates == 0  # refused before the card existed

        with payment(agent_name="trip-agent", idempotency_key="data-2", prev_hash=last()) as p:
            data.get(seller.url)  # 0.01 more in USDC still fits: USD's refusal held nothing
        chain.append(p.receipt)
        assert seller.paid == 2 and mpp_seller.paid == 1 and merchant.completes == 1
        assert limits.left == {"USD": "0.5", "USDC": "0", "pathUSD": "0"}
    finally:
        mpp_seller.close()

    rows = [(r.to_dict()["railDetail"]["rail"], r.status) for r in chain]
    assert rows == [
        ("x402", "settled"),
        ("mpp", "settled"),
        ("acp", "settled"),
        ("card", "policy_blocked"),
        ("x402", "settled"),
    ]
    assert all(policy_ids(r.to_dict()) == {"trip"} for r in chain)  # every rail asked the one policy

    # A later run passes the receipts it kept: the same spend, from them alone.
    kept = [r.to_dict() for r in chain]
    again = policy(policy_id="trip", budget=budgets, receipts=kept)
    assert again.spent == limits.spent

    report = verify(
        [r.to_dict() for r in chain],
        [signer.public_key()],
        checks=[x402.X402Checks(), mpp.MPPChecks(), acp.ACPChecks(), card.CardChecks()],
    )
    assert report.ok and report.count == 5 and report.chains == 1, report
