"""A price a receipt can't hold (below zero, or in no currency), from a seller on each rail: the payment still gets a
receipt, which says null where the amount is unknown and passes verify(). One that doesn't pass would break the whole
chain, and a seller must not be able to write it there."""

import asyncio
import contextlib

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 --group rails ...")
pytest.importorskip("mpp", reason="install with: uv run --group x402 --group rails ...")
pytest.importorskip("ucp_sdk", reason="install with: uv run --group x402 --group rails ...")

from eth_account import Account
from support.checkout_shop import COMPLETE, Shop
from support.mpp_seller import StubMppSeller, payer
from support.values import present
from support.x402_seller import StubSeller
from x402 import x402Client, x402ClientSync
from x402.mechanisms.evm.exact import register_exact_evm_client
from x402.mechanisms.evm.signers import EthAccountSigner

from linkhash import provo
from linkhash.provo import NO_POLICY, LocalSigner, payment, policy, verify
from linkhash.provo.rails import acp, mpp, ucp, x402

SIGNER = LocalSigner(bytes(range(32)))
BLOCK = {"agent_name": "a", "idempotency_key": "k", "prev_hash": None}


def checked(p) -> dict:
    receipt = present(p.receipt).to_dict()
    report = verify([receipt], [SIGNER.public_key()])
    assert report.ok, report.error
    return receipt


def bought_over_x402(**seller) -> dict:
    stub = StubSeller()
    for name, value in seller.items():
        setattr(stub, name, value)
    client = x402ClientSync()
    register_exact_evm_client(client, EthAccountSigner(Account.create()))
    session = x402.attach(SIGNER, client, policy=NO_POLICY)
    try:
        with payment(**BLOCK) as p, contextlib.suppress(Exception):  # the SDK refuses some of them, in its own words
            session.get(stub.url)
    finally:
        stub.close()
    receipt = checked(p)
    assert stub.paid == (receipt["outcome"]["status"] == "settled")
    return receipt


def test_a_settlement_reported_below_zero_is_not_a_reported_amount():
    receipt = bought_over_x402(settles_at="-1")
    assert receipt["outcome"]["status"] == "settled" and receipt["amountReported"] is None


@pytest.mark.parametrize("terms", [{"price": "-5"}, {"price": "-5", "version": 1}, {"asset": ""}])
def test_an_x402_price_a_receipt_can_t_hold_is_null_on_it(terms):
    assert bought_over_x402(**terms)["offer"]["amount"] is None


@pytest.mark.parametrize("terms", [{"amount": "-5"}, {"amount": "abc"}, {"amount": "1.5"}, {"currency": ""}])
def test_an_mpp_price_a_receipt_can_t_hold_isn_t_paid(terms):
    """The stand-in payer would pay any of them, and its seller would say it is paid."""
    seller = StubMppSeller()
    for name, value in terms.items():
        setattr(seller, name, value)

    async def go():
        http = mpp.attach(SIGNER, [payer()], policy=NO_POLICY)
        with payment(**BLOCK) as p, contextlib.suppress(Exception):
            await http.get(seller.url)
        return p

    try:
        receipt = checked(asyncio.run(go()))
    finally:
        seller.close()
    assert receipt["offer"]["amount"] is None and receipt["outcome"]["status"] == "failed" and seller.paid == 0


@pytest.mark.parametrize("rail, price", [("x402", "-5"), ("mpp", "-5"), ("mpp", "abc")])
def test_a_quote_whose_price_can_t_be_read_isn_t_payable(rail, price):
    """Catches a quote that says it can be paid, and pay(quote) then failing on its missing price."""

    async def go():
        if rail == "mpp":
            seller = StubMppSeller()
            seller.amount = price
            http = mpp.attach(SIGNER, [payer()], policy=NO_POLICY)
        else:
            seller = StubSeller()
            seller.price = price
            client = x402Client()
            register_exact_evm_client(client, EthAccountSigner(Account.create()))
            http = x402.attach(SIGNER, client, policy=NO_POLICY)
        try:
            return await provo.aquote(seller.url, rails=[http])
        finally:
            seller.close()

    quote = asyncio.run(go())
    assert not quote.payable and present(quote.offer)["amount"] is None


@pytest.mark.parametrize("answer", [200, 400, "lost"])
@pytest.mark.parametrize("rail, total, currency", [("acp", -5, "usd"), ("ucp", 1000, "")])
def test_a_checkout_s_total_a_receipt_can_t_hold_is_left_out(rail, total, currency, answer):
    receipt = checked(bought_at_a_shop(rail, total, currency, answer, NO_POLICY))
    assert receipt["offer"] is None and receipt["intent"]["maxMoney"] is None
    assert receipt["outcome"]["status"] == ("failed" if answer == 400 else "settlement_unknown")


@pytest.mark.parametrize("rail, total, currency", [("acp", -5, "usd"), ("ucp", 1000, "")])
def test_a_policy_refuses_a_checkout_whose_total_can_t_be_read(rail, total, currency):
    receipt = checked(bought_at_a_shop(rail, total, currency, 200, policy(policy_id="p", max_per_tx={"USD": "20"})))
    assert receipt["outcome"]["status"] == "policy_blocked"


def bought_at_a_shop(rail, total, currency, answer, rules):
    shop = Shop(rail, {"c": {"total": total, "merchant": "m"}}, currency=currency)
    shop.complete_with = answer
    client = shop.client({"acp": acp, "ucp": ucp}[rail].attach, SIGNER, policy=rules)
    with payment(**BLOCK) as p, contextlib.suppress(Exception):
        client.get(f"/{shop.path}/c")
        client.post(f"/{shop.path}/c/complete", json=COMPLETE[rail])
    return p
