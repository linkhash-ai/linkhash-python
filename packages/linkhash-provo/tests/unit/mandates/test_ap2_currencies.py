"""A mandate decides a UCP checkout under UCP's AP2 extension in its own currency, after your policy, and takes no
peg: nothing is converted. Crypto (x402, MPP, and their payment channels) never carries a mandate, so your policy
decides it alone; with the mandate and no policy, it's refused, since a mandate never decides alone. Mandates open
together only one per currency, and each checkout is decided by the one that counts its currency. A mandate counts
fiat only: one in a token is refused when it's made. Offline."""

import asyncio

import pytest

httpx = pytest.importorskip("httpx", reason="install with: uv run --group rails ...")
pytest.importorskip("ucp_sdk", reason="install with: uv run --group rails ...")
pytest.importorskip("ap2", reason="install with: uv run --group ap2 ...")

from jwcrypto.jwk import JWK  # noqa: E402
from support.ap2_bank import AGENT, BANK, amount_range, budget, issue, payees  # noqa: E402
from support.sdks import needs  # noqa: E402
from support.ucp_ap2 import (  # noqa: E402
    CREDENTIAL_PROVIDER,
    SIGNER,
    CredentialProvider,
    SignedBusiness,
    buy,
    checkout_mandate,
    shop_jwk,
)

from linkhash import provo  # noqa: E402
from linkhash.provo import NO_POLICY, PolicyBlocked, payment, policy  # noqa: E402
from linkhash.provo.mandates.ap2 import check_chain, mandate  # noqa: E402
from linkhash.provo.rails import ucp  # noqa: E402


def in_(currency, **kw):
    """A mandate for at most 100 a payment, in currency."""
    return mandate(issue(amount_range(100, currency=currency)), issuer_key=BANK, agent_key=AGENT, **kw)


def d(p) -> dict:
    return p.receipt.to_dict()


def x402_session(assets=None, controls=None, policy=NO_POLICY):
    from eth_account import Account
    from x402 import x402ClientSync
    from x402.mechanisms.evm.exact import register_exact_evm_client
    from x402.mechanisms.evm.signers import EthAccountSigner

    from linkhash.provo.rails import x402

    client = x402ClientSync()
    register_exact_evm_client(client, EthAccountSigner(Account.create()))
    if controls is not None:
        client.set_spend_controls(controls)
    return x402.attach(SIGNER, client, policy=policy, assets=assets)


def x402_pay(session, url, key):
    with payment(agent_name="a", idempotency_key=key, prev_hash=None) as p:
        session.get(url)
    return p


# ---- a mandate takes no peg, and one mandate per currency ---------------------------------------------------


def test_a_mandate_takes_no_peg():
    with pytest.raises(TypeError, match="pegged"):
        in_("USD", pegged=["USDC"])
    with pytest.raises(TypeError, match="pegged"):
        unknown: dict = {"pegged": {"USD": ["USDC"]}}  # as a dict: the type checker refuses the keyword too
        check_chain([], issuer_keys=JWK.from_json(BANK.export_public()), **unknown)


def test_provo_verify_takes_no_peg(tmp_path, capsys):
    from linkhash.provo.cli import main

    (tmp_path / "receipts.jsonl").write_text("")
    with pytest.raises(SystemExit) as e:
        main(["verify", str(tmp_path / "receipts.jsonl"), "--receipt-signer-key", "agent.pub", "--pegged", "USD=USDC"])
    assert e.value.code == 2 and "--pegged" in capsys.readouterr().err


@pytest.mark.parametrize("token", ["USDC", "ETH"])
def test_a_mandate_in_a_token_is_refused_when_it_s_made(token):
    """AP2 decides fiat only, and your policy decides crypto: a mandate whose amount limit (an AmountRange, a
    Budget) is in a token is refused when it's made, pointing to provo.policy(), whether the token has four letters
    (USDC) or three, as a currency code has (ETH). Catches a token's mandate made and counted as fiat: a 10 USDC
    budget said to have 1000 left (AP2's cents read back with no decimals), or any three letters taken for ISO
    4217's."""
    for limit in (amount_range(10, currency=token), budget(10, currency=token)):
        with pytest.raises(ValueError, match=rf"^ap2: {token} isn't an ISO 4217 currency: .*provo\.policy\(\)"):
            mandate(issue(limit), issuer_key=BANK, agent_key=AGENT)


def test_a_receipt_in_another_currency_isn_t_counted_as_the_mandate_s():
    """A receipt made under a USD mandate that says EUR was charged. Catches 300 EUR counted as 300 USD, or as
    nothing: mandate() won't start from a total it can't tell, and check_chain() reports the receipt."""
    token = issue(budget(500))
    p, *_ = buy(SignedBusiness(30000), token)
    r = {**d(p), "amountSettled": {"amount": "300", "currency": "EUR"}}
    why = "ap2: EUR isn't the mandate's currency (USD): nothing is converted"
    with pytest.raises(ValueError) as e:
        mandate(token, issuer_key=BANK, agent_key=AGENT, receipts=[r])
    assert str(e.value) == f"receipt {r['receiptId']}: {why}"
    [report] = check_chain([r], issuer_keys=JWK.from_json(BANK.export_public()))
    assert not report.ok and report.violations == [(r["receiptId"], why)]


def test_one_mandate_per_currency():
    """Catches two mandates open that would both decide a payment, one of them never asked: two in a currency, or one
    with no money limit, which counts every currency, beside any other."""
    with (
        pytest.raises(ValueError, match="count every currency"),
        mandate(issue(payees("trip-shop")), issuer_key=BANK, agent_key=AGENT),
        in_("USD"),
    ):
        pass
    with pytest.raises(ValueError, match="two mandates count USD"), in_("USD"), in_("USD"):
        pass
    with in_("USD"), in_("EUR"):  # two currencies: each its own
        pass


def test_each_checkout_is_decided_by_the_mandate_in_its_currency():
    """pay(mandates=[usd, eur]) through a client attached with a policy: a UCP checkout in EUR is decided (and its
    mandates closed) by the EUR mandate, one in USD by the USD mandate, each after the policy."""
    from support.ucp_business import BASE, instrument

    def client(business):
        return ucp.attach(
            SIGNER,
            httpx.Client(transport=httpx.MockTransport(business)),
            policy=provo.policy(policy_id="agent", max_per_tx={"USD": "1000", "EUR": "1000"}),
            business_keys=[shop_jwk(business.key)],
        )

    for currency in ("EUR", "USD"):
        usd = in_("USD", checkout_mandate=checkout_mandate("trip-shop"))
        eur = in_("EUR", checkout_mandate=checkout_mandate("trip-shop"))
        p = provo.pay(
            BASE,
            rails=[client(SignedBusiness(3000, currency=currency))],
            mandates=[usd, eur],
            agent_name="trip-agent",
            idempotency_key=f"k-{currency}",
            prev_hash=None,
            options=provo.ucp(
                cart={"line_items": [{"item": {"id": "fares"}, "quantity": 1}], "payment": instrument()},
                credential=CredentialProvider(),
                credential_provider=CREDENTIAL_PROVIDER,
            ),
        )
        decided = eur if currency == "EUR" else usd
        assert d(p)["outcome"]["status"] == "settled"
        assert d(p)["intent"]["mandateRef"].startswith(f"ap2:{decided.id}:")
        assert decided.uses == 1 and (usd if decided is eur else eur).uses == 0


# ---- crypto never carries a mandate: your policy decides it alone ---------------------------------------------


AGENT_POLICY = {"USDC": "1", "pathUSD": "1"}  # your policy's limits, per token


def by_the_policy_alone(decisions) -> bool:
    """The policy decided, and the mandate didn't come in (a rail's own controls may have, PRF §3.5)."""
    return "agent" in [x["policyId"] for x in decisions] and not any(
        why.startswith("ap2:") for x in decisions for why in x["reasons"]
    )


def test_an_x402_payment_under_a_mandate_is_the_policy_s(seller):
    """With the user's mandate open, an x402 payment (USDC, a token AP2 doesn't count) through a client attached with
    your policy is decided by the policy alone, quoted and paid, and its receipt carries no mandate. Through a client
    attached with no policy (NO_POLICY), it's refused."""
    pytest.importorskip("x402")
    from linkhash.provo import QuoteStatus
    from linkhash.provo.rails import x402

    session = x402_session(policy=policy(policy_id="agent", max_per_tx=AGENT_POLICY))
    with in_("USD") as m:
        q = x402.quote(session, seller.url)
        p = x402_pay(session, seller.url, "k1")
    assert q.verdict is not None
    assert q.status is QuoteStatus.OFFERED and by_the_policy_alone(q.verdict["decisions"])
    r = d(p)
    assert r["outcome"]["status"] == "settled" and r["intent"]["mandateRef"] is None and m.uses == 0
    assert by_the_policy_alone(r["verdict"]["decisions"])
    with pytest.raises(Exception, match="never decides a payment alone"), in_("USD"):  # the SDK's error, carrying it
        x402_pay(x402_session(), seller.url, "k2")
    assert seller.paid == 1


@needs("mpp")
def test_an_mpp_payment_under_a_mandate_is_the_policy_s():
    from support.mpp_seller import StubMppSeller, payer

    from linkhash.provo.rails import mpp

    seller = StubMppSeller()
    governed = mpp.attach(SIGNER, [payer()], policy=policy(policy_id="agent", max_per_tx=AGENT_POLICY))
    alone = mpp.attach(SIGNER, [payer()], policy=NO_POLICY)

    async def pay(http, key):
        with payment(agent_name="a", idempotency_key=key, prev_hash=None) as p:
            await http.get(seller.url)
        return p

    try:
        with in_("USD"):
            p = asyncio.run(pay(governed, "k1"))
        assert d(p)["outcome"]["status"] == "settled" and d(p)["intent"]["mandateRef"] is None
        with pytest.raises(PolicyBlocked, match="never decides a payment alone"), in_("USD"):
            asyncio.run(pay(alone, "k2"))
        assert seller.paid == 1
    finally:
        seller.close()


# ---- payment channels are crypto too: the policy decides the deposit ------------------------------------------


def test_an_x402_channel_under_a_mandate_is_the_policy_s():
    pytest.importorskip("x402")
    from eth_account import Account
    from support.x402_batch import KEY, NET, BatchNode, BatchSeller
    from x402 import x402ClientSync
    from x402.mechanisms.evm.batch_settlement.client import BatchSettlementEvmScheme
    from x402.mechanisms.evm.signers import EthAccountSigner

    from linkhash.provo.rails import x402

    node = BatchNode()
    seller = BatchSeller(node)

    def channel(policy):
        client = x402ClientSync()
        client.register(NET, BatchSettlementEvmScheme(EthAccountSigner(Account.from_key(KEY))))
        return x402.attach(SIGNER, client, policy=policy)

    try:
        with pytest.raises(PolicyBlocked, match="never decides a payment alone"), in_("USD"):
            x402_pay(channel(NO_POLICY), seller.url, "k1")  # the deposit, with the mandate alone: never sent
        with in_("USD"):
            p = x402_pay(channel(policy(policy_id="agent", max_per_tx=AGENT_POLICY)), seller.url, "k2")
        deposit = p.receipts[0].to_dict()
        assert deposit["intent"]["mandateRef"] is None
        assert by_the_policy_alone(deposit["verdict"]["decisions"])
    finally:
        seller.close()
        node.close()


@needs("mpp")
def test_an_mpp_session_under_a_mandate_is_the_policy_s():
    from support.mpp_session import SessionSeller, TempoNode, manager

    from linkhash.provo.rails.mpp import session_transport

    node = TempoNode()
    seller = SessionSeller(node)

    async def go(key, limits):
        async with manager(session_transport(SIGNER, policy=limits), node, max_deposit="0.1") as m:
            with payment(agent_name="a", idempotency_key=key, prev_hash=None) as p:
                await m.fetch(seller.url)
        return p

    try:
        with pytest.raises(PolicyBlocked, match="never decides a payment alone"), in_("USD"):
            asyncio.run(go("k1", NO_POLICY))  # the deposit, with the mandate alone: never sent
        with in_("USD"):
            p = asyncio.run(go("k2", policy(policy_id="agent", max_per_tx=AGENT_POLICY)))
        deposit = p.receipts[0].to_dict()
        assert deposit["intent"]["mandateRef"] is None
        assert by_the_policy_alone(deposit["verdict"]["decisions"])
    finally:
        seller.close()
        node.close()
