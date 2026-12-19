"""policy() on every rail, offline: each rail asks the policies its client was attached with (attach(policy=…)) where
it first knows the most it can charge, before anything leaves. An allow holds the amount and carries a decision token,
which verify checks against the receipt; a refusal stops the payment (PolicyBlocked) with nothing sent."""

import asyncio

import pytest

httpx = pytest.importorskip("httpx", reason="install with: uv run --group rails ...")

from support.sdks import CHECKOUT_RAILS, needs  # noqa: E402
from support.values import present  # noqa: E402

from linkhash.provo import ApprovalRequired, Decision, LocalSigner, Money, PolicyBlocked, payment, policy, verify  # noqa: E402
from linkhash.provo.spec.tokens import read  # noqa: E402
from linkhash.provo.spec.verdicts import deciding  # noqa: E402

SIGNER = LocalSigner(bytes(range(32)))


def d(r) -> dict:
    return r if isinstance(r, dict) else r.to_dict()


def decided_by(r, policy_id) -> dict:
    """The decision policy_id made on receipt r."""
    (found,) = [x for x in d(r)["verdict"]["decisions"] if x["policyId"] == policy_id]
    return found


def assert_token_binds(r, policy_id):
    """The policy allowed it, with a decision token naming that decision, this agent and this intent and offer."""
    found = decided_by(r, policy_id)
    assert found["kind"] == "allow" and found["policyMode"] == "local" and found["policyVersion"] == 1
    _, claims, _, _ = read(found["decisionToken"])
    assert claims["iss"] == claims["agentFp"] == SIGNER.fingerprint and claims["decisionId"] == found["decisionId"]


# ---- MPP: a session's deposits, and a charge ---------------------------------------------------


@pytest.fixture
def shop():
    pytest.importorskip("mpp", reason="install with: uv run --group rails ...")
    from support.mpp_session import SessionSeller, TempoNode

    node = TempoNode()
    seller = SessionSeller(node)  # 0.01 pathUSD a request, a suggested deposit of 0.05
    yield node, seller
    seller.close()
    node.close()


def summary(receipts) -> list[tuple]:
    out = []
    for r in map(d, receipts):
        amount = r["amountSettled"] or r["intent"]["maxMoney"] or {}
        out.append((r["outcome"]["status"], r["railDetail"].get("sessionAction"), amount.get("amount")))
    return out


def test_a_policy_decides_each_deposit_and_refuses_a_top_up_it_can_t_afford(shop):
    from support.mpp_session import CHAIN, manager

    from linkhash.provo.rails.mpp import MPPChecks, MPPConfig, resolve_session, session_transport

    node, seller = shop

    async def buy(m, saved, key, raises=None):
        prev, p = d(saved[-1])["receiptHash"] if saved else None, None
        try:
            with payment(agent_name="route-agent", idempotency_key=key, prev_hash=prev) as p:
                await m.fetch(seller.url)
        except Exception as e:
            if raises is None or not isinstance(e, raises):
                raise
            present(p).error = e  # the block was open when the request raised
        saved += present(p).receipts
        return present(p)

    async def go():
        saved: list = []
        limits = policy(policy_id="routes", budget={"pathUSD": "0.08"}, receipts=[])
        async with manager(session_transport(SIGNER, policy=limits), node, max_deposit="0.1") as m:
            opened = await buy(m, saved, "route-0")  # the open: its deposit, decided
            for i in range(1, 5):
                await buy(m, saved, f"route-{i}")  # vouchers: they spend from the deposit, nothing to decide
            spent_while_open = limits.spent
            refused = await buy(m, saved, "route-5", raises=PolicyBlocked)  # needs a top-up of 0.05 more
            assert not m.channel.uncertain_top_up  # refused before it left, not lost
            await m.close()
        config = MPPConfig(rpc={CHAIN: node.url})
        saved += resolve_session(saved, prev_hash=d(saved[-1])["receiptHash"], signer=SIGNER, config=config)
        again = policy(policy_id="routes", budget={"pathUSD": "0.08"}, receipts=saved)  # as a new run's, from the chain
        return opened, refused, spent_while_open, again.spent, saved

    opened, refused, spent_while_open, spent_after, saved = asyncio.run(go())
    deposit, request = opened.receipts
    assert summary([deposit, request]) == [("escrowed", "open", "0.05"), ("pending", "open", "0.01")]
    assert_token_binds(deposit, "routes")
    assert d(request)["verdict"] is None  # the request spends from the deposit: nothing decided it
    assert isinstance(refused.error, PolicyBlocked) and summary(refused.receipts) == [("policy_blocked", None, "0.05")]
    reasons = present(deciding(d(refused.receipt)["verdict"]))["reasons"]
    assert reasons == ["budget", "remaining:0.03"]  # 0.05 in escrow, a 0.05 top-up asked: 0.03 was left
    assert seller.served == 5 and {c["deposit"] for c in seller.channels.values()} == {50000}  # no top-up reached it
    assert spent_while_open == {"pathUSD": "0.05"} and spent_after == {"pathUSD": "0.05"}  # the deposit, once
    report = verify(list(map(d, saved)), [SIGNER.public_key()], checks=[MPPChecks()])
    assert report.ok and report.chains == 1, report


def test_a_top_up_the_policy_allows_carries_its_own_decision(shop):
    from support.mpp_session import manager

    from linkhash.provo.rails.mpp import MPPChecks, session_transport

    node, seller = shop

    async def go():
        saved: list = []
        limits = policy(policy_id="routes", max_per_tx={"pathUSD": "0.05"})
        async with manager(session_transport(SIGNER, policy=limits), node, max_deposit="0.1") as m:
            for i in range(6):  # the 6th request tops the channel up, in its own block
                prev = d(saved[-1])["receiptHash"] if saved else None
                with payment(agent_name="route-agent", idempotency_key=f"route-{i}", prev_hash=prev) as p:
                    await m.fetch(seller.url)
                saved += p.receipts
            await m.close()
        return saved

    saved = asyncio.run(go())
    top_up = [r for r in map(d, saved) if r["railDetail"].get("sessionAction") == "topUp"]
    assert summary(top_up) == [("escrowed", "topUp", "0.05")]
    assert_token_binds(top_up[0], "routes")  # decided before it left, as the open was
    assert verify(list(map(d, saved)), [SIGNER.public_key()], checks=[MPPChecks()]).ok


def test_an_mpp_charge_under_a_policy():
    pytest.importorskip("mpp", reason="install with: uv run --group rails ...")
    from support.mpp_seller import StubMppSeller, payer

    from linkhash.provo.rails.mpp import MPPChecks, attach

    s = StubMppSeller()
    try:
        http = attach(SIGNER, [payer()], policy=policy(policy_id="charges", max_per_tx={"pathUSD": "0.05"}))

        async def pay(key, prev=None):
            with payment(agent_name="a", idempotency_key=key, prev_hash=prev) as p:
                try:
                    await http.get(s.url)
                except PolicyBlocked as e:
                    p.error = e
            return p

        ok = asyncio.run(pay("k1"))
        s.amount = "2000000"  # 2 pathUSD: over the cap
        assert ok.receipt is not None
        with pytest.raises(PolicyBlocked) as refused:
            asyncio.run(pay("k2", ok.receipt.receipt_hash))
        no = refused.value.payment
    finally:
        s.close()
    assert no is not None
    assert no.receipt is not None
    assert ok.receipt is not None
    assert ok.receipt.status == "settled" and no.receipt.status == "policy_blocked" and s.paid == 1
    assert_token_binds(ok.receipt, "charges")
    assert d(ok.receipt)["intent"]["to"] == {"url": s.url}  # whom it was decided for: the URL asked
    assert present(deciding(d(no.receipt)["verdict"]))["reasons"] == ["per_tx_cap"]
    assert verify([d(ok.receipt), d(no.receipt)], [SIGNER.public_key()], checks=[MPPChecks()]).ok


# ---- ACP and UCP: at the allowance or token limit, else the checkout's total ---------------------


def test_acp_under_a_policy():
    from support.acp_merchant import BASE, Merchant

    from linkhash.provo.rails import acp

    seller = Merchant()  # 899 USD

    def shop_under(limits):
        """A client of the merchant's, attached under limits."""
        return acp.attach(SIGNER, httpx.Client(base_url=BASE, transport=httpx.MockTransport(seller)), policy=limits)

    allowance = {"max_amount": 89900, "currency": "usd", "checkout_session_id": "cs_1", "merchant_id": "conf-shop"}
    shop = shop_under(policy(policy_id="checkout", max_per_tx={"USD": "500"}))
    with (
        payment(agent_name="trip-agent", idempotency_key="ticket", prev_hash=None) as p,
        pytest.raises(PolicyBlocked, match="per_tx_cap"),
    ):
        shop.post("/checkout_sessions", json={})
        shop.post("/agentic_commerce/delegate_payment", json={"allowance": allowance})  # before the token is issued
    assert p.receipt is not None
    assert seller.completes == 0 and p.receipt.status == "policy_blocked"

    shop = shop_under(policy(policy_id="checkout", max_per_tx={"USD": "1000"}, merchant_allowlist=["conf-shop"]))
    with payment(agent_name="trip-agent", idempotency_key="ticket-2", prev_hash=p.receipt.receipt_hash) as q:
        shop.post("/checkout_sessions", json={})
        shop.post("/agentic_commerce/delegate_payment", json={"allowance": allowance})
        shop.post("/checkout_sessions/cs_1/complete", json={"payment_data": {"instrument": {"type": "card"}}})
    assert q.receipt is not None
    assert seller.completes == 1 and q.receipt.status == "settled"
    assert_token_binds(q.receipt, "checkout")  # decided at the allowance, before it was issued
    assert d(q.receipt)["intent"]["to"]["merchantId"] == "conf-shop"
    report = verify([d(p.receipt), d(q.receipt)], [SIGNER.public_key()], checks=[acp.ACPChecks()])
    assert report.ok, report.error


@needs("ucp_sdk")
def test_ucp_under_a_policy():
    from support.ucp_business import BASE, Business, instrument

    from linkhash.provo.rails import ucp

    b = Business()  # 899 USD
    limits = policy(policy_id="checkout", max_per_tx={"USD": "500"})
    shop = ucp.attach(SIGNER, httpx.Client(base_url=BASE, transport=httpx.MockTransport(b)), policy=limits)
    made = []
    for key, total in (("ticket", 89900), ("ticket-2", 30000)):
        b.total = total
        prev = made[-1].receipt.receipt_hash if made else None
        with payment(agent_name="trip-agent", idempotency_key=key, prev_hash=prev) as p:
            c = shop.post("/checkout-sessions", json={}).json()
            try:
                shop.post(f"/checkout-sessions/{c['id']}/complete", json={"payment": instrument()})
            except PolicyBlocked as e:
                p.error = e
        made.append(p)
    refused, paid = made
    assert isinstance(refused.error, PolicyBlocked) and refused.receipt.status == "policy_blocked"
    assert paid.receipt.status == "settled" and b.completes == 1  # the 899 checkout was never completed
    assert_token_binds(paid.receipt, "checkout")
    chain = [d(x.receipt) for x in made]
    assert chain[1]["offer"]["payTo"] == "https://shop.example"  # the business, by the origin it answers at
    assert verify(chain, [SIGNER.public_key()], checks=[ucp.UCPChecks()]).ok


class Asks:
    """An engine that asks a person first, for every payment."""

    def decide(self, request):
        return Decision("ask", ("above_approval_threshold",))


def _ask_on_acp(limits):
    from support.acp_merchant import BASE, Merchant

    from linkhash.provo.rails import acp

    seller = Merchant()
    shop = acp.attach(SIGNER, httpx.Client(base_url=BASE, transport=httpx.MockTransport(seller)), policy=limits)
    allowance = {"max_amount": 89900, "currency": "usd", "checkout_session_id": "cs_1", "merchant_id": "conf-shop"}
    with payment(agent_name="trip-agent", idempotency_key="ask", prev_hash=None) as p:
        shop.post("/checkout_sessions", json={})
        try:
            shop.post("/agentic_commerce/delegate_payment", json={"allowance": allowance})
        except (ApprovalRequired, PolicyBlocked) as e:
            p.error = e
    return p, seller.completes


def _ask_on_ucp(limits):
    from support.ucp_business import BASE, Business, instrument

    from linkhash.provo.rails import ucp

    b = Business()
    shop = ucp.attach(SIGNER, httpx.Client(base_url=BASE, transport=httpx.MockTransport(b)), policy=limits)
    with payment(agent_name="trip-agent", idempotency_key="ask", prev_hash=None) as p:
        c = shop.post("/checkout-sessions", json={}).json()
        try:
            shop.post(f"/checkout-sessions/{c['id']}/complete", json={"payment": instrument()})
        except (ApprovalRequired, PolicyBlocked) as e:
            p.error = e
    return p, b.completes


def _ask_on_a_card(limits):
    stripe = pytest.importorskip("stripe", reason="install with: uv run --group rails ...")
    from support.stripe_issuing import FakeIssuing

    from linkhash.provo.rails.card import stripe as card

    issuing = FakeIssuing()
    client = stripe.StripeClient("sk_test_fake", http_client=issuing)
    cards = card.attach(SIGNER, client, policy=limits, issuing=True, cardholder="ich_1")
    with payment(agent_name="trip-agent", idempotency_key="ask", prev_hash=None) as p:
        try:
            cards.issue(Money("118.00", "USD"), merchant="Example Air", merchant_id="air-1")
        except (ApprovalRequired, PolicyBlocked) as e:
            p.error = e
    return p, issuing.creates


@pytest.mark.parametrize(
    "pay",
    [
        pytest.param(_ask_on_acp, id="acp"),
        pytest.param(_ask_on_ucp, id="ucp", marks=needs("ucp_sdk")),
        pytest.param(_ask_on_a_card, id="card"),
    ],
)
def test_an_ask_on_a_checkout_or_a_card_waits_for_a_person(pay):
    """A policy that asks stops the payment for a person's approval, on every rail: pending (human_approval),
    nothing signed, ApprovalRequired; never a refusal of the adapter's own (a deny beats an ask)."""
    p, made = pay(policy(policy_id="approvals", decider=Asks()))
    r = d(p.receipt)
    assert isinstance(p.error, ApprovalRequired) and made == 0
    assert r["outcome"]["status"] == "pending" and r["outcome"]["pendingReason"] == "human_approval"
    assert r["verdict"]["kind"] == "ask" and [x["kind"] for x in r["verdict"]["decisions"]] == ["ask"]
    assert verify([r], [SIGNER.public_key()]).ok


# ---- cards: at the card's limit, the most it can charge ---------------------------------------------


def test_cards_under_a_policy():
    stripe = pytest.importorskip("stripe", reason="install with: uv run --group rails ...")
    from support.stripe_issuing import FakeIssuing

    from linkhash.provo.rails.card import stripe as card

    issuing = FakeIssuing()
    limits = policy(policy_id="trip", budget={"USD": "2000"}, merchant_allowlist=["air-1"], receipts=[])
    client = stripe.StripeClient("sk_test_fake", http_client=issuing)
    cards = card.attach(SIGNER, client, policy=limits, issuing=True, cardholder="ich_1")
    saved = []

    def buy(usd, key):
        prev = d(saved[-1])["receiptHash"] if saved else None
        with payment(agent_name="trip-agent", idempotency_key=key, prev_hash=prev) as p:
            try:
                cards.issue(Money(f"{usd:.2f}", "USD"), merchant="Example Air", merchant_id="air-1")
            except PolicyBlocked as e:
                p.error = e
        saved.append(p.receipt)
        return p

    flight = buy(1180, "flight")
    hotel = buy(900, "hotel")  # 1179.50 charged + 900 > 2000
    assert flight.receipt is not None
    assert flight.receipt.status == "settled" and limits.spent == {"USD": "1179.5"}  # what it charged, not its limit
    assert isinstance(hotel.error, PolicyBlocked) and issuing.creates == 1  # no card was issued for the hotel
    assert present(deciding(d(hotel.receipt)["verdict"]))["reasons"] == ["budget", "remaining:820.5"]
    assert_token_binds(flight.receipt, "trip")
    assert verify(list(map(d, saved)), [SIGNER.public_key()], checks=[card.CardChecks()]).ok


# ---- where each rail decides: at the most it can charge -----------------------------------------------


def test_x402_upto_is_decided_at_its_maximum_and_counted_at_its_charge(seller):
    """An upto offer (x402's SDK pays it with Permit2) is decided at its maximum, and counted at what its settlement
    reports it charged."""
    pytest.importorskip("x402")
    from eth_account import Account
    from x402 import x402ClientSync
    from x402.mechanisms.evm.signers import EthAccountSigner
    from x402.mechanisms.evm.upto.client import UptoEvmScheme

    from linkhash.provo import PolicyBlocked
    from linkhash.provo.rails.x402 import attach

    client = x402ClientSync()
    client.register("eip155:*", UptoEvmScheme(EthAccountSigner(Account.create())))
    limits = policy(policy_id="data", budget={"USDC": "0.6"}, receipts=[])
    s = attach(SIGNER, client, policy=limits)
    seller.scheme, seller.settles_at = "upto", "150000"

    seller.price = "700000"  # upto 0.7 > a 0.6 budget: not signed
    with pytest.raises(PolicyBlocked), payment(agent_name="a", idempotency_key="big", prev_hash=None) as p:
        s.get(seller.url, timeout=10)
    assert p.receipt is not None
    assert p.receipt.status == "policy_blocked" and seller.paid == 0
    assert present(deciding(d(p.receipt)["verdict"]))["reasons"] == ["budget", "remaining:0.6"]
    seller.price = "500000"  # upto 0.5 fits
    with payment(agent_name="a", idempotency_key="ok", prev_hash=p.receipt.receipt_hash) as q:
        s.get(seller.url, timeout=10)
    r = d(q.receipt)
    assert r["intent"]["maxMoney"] == {"amount": "0.5", "currency": "USDC"}  # decided at its maximum
    assert r["amountSettled"] == {"amount": "0.15", "currency": "USDC"}
    assert limits.spent == {"USDC": "0.15"} and limits.left == {"USDC": "0.45"}  # counted at its charge


def test_a_card_the_agent_issued_is_decided_at_its_own_limit():
    stripe = pytest.importorskip("stripe", reason="install with: uv run --group rails ...")
    from support.stripe_issuing import FakeIssuing

    from linkhash.provo.rails.card import stripe as card

    issuing = FakeIssuing()
    limits = policy(policy_id="trip", max_per_tx={"USD": "1500"})
    client = stripe.StripeClient("sk_test_fake", http_client=issuing)
    cards = card.attach(SIGNER, client, policy=limits)  # read-only
    fits, too_big, unlimited = issuing.own_card(120000), issuing.own_card(250000), issuing.own_card(None)
    with payment(agent_name="trip-agent", idempotency_key="fits", prev_hash=None) as p:
        cards.paying_with(fits, merchant="Example Air")
        issuing.charge(fits)
    assert p.receipt is not None
    assert p.receipt.status == "settled" and limits.spent == {"USD": "1179.5"}
    for card_id, why in ((too_big, "per_tx_cap"), (unlimited, "no spending limit")):
        with (
            payment(agent_name="trip-agent", idempotency_key=card_id, prev_hash=None) as p,
            pytest.raises(PolicyBlocked, match=why),
        ):
            cards.paying_with(card_id, merchant="Example Air")
        assert p.receipt is not None
        assert p.receipt.status == "policy_blocked"
    assert issuing.writes == 0  # read-only: Provo never wrote to the issuer


def test_a_quote_is_decided_but_holds_and_counts_nothing():
    from support.acp_merchant import BASE, Merchant

    from linkhash.provo import QuoteStatus
    from linkhash.provo.rails import acp

    seller = Merchant()

    def shop_under(limits):
        """A client of the merchant's, attached under limits."""
        return acp.attach(SIGNER, httpx.Client(base_url=BASE, transport=httpx.MockTransport(seller)), policy=limits)

    limits = policy(policy_id="trip", budget={"USD": "500"}, receipts=[])
    shop_ = shop_under(limits)
    sid = shop_.post("/checkout_sessions", json={}).json()["id"]  # 899 USD
    q = acp.quote(shop_, sid)
    assert q.status is QuoteStatus.OFFERED and not q.allowed and present(deciding(q.verdict))["reasons"][0] == "budget"
    assert limits.held == {} and limits.spent == {}
    limits = policy(policy_id="trip", budget={"USD": "1000"}, receipts=[])
    shop_ = shop_under(limits)
    for _ in range(3):  # quoting again and again spends nothing
        q = acp.quote(shop_, sid)
    assert q.allowed and limits.held == {} and limits.spent == {}
    with payment(agent_name="trip-agent", idempotency_key="ticket", prev_hash=None) as p:
        shop_.get(f"/checkout_sessions/{sid}")  # decided again, from scratch
        shop_.post(f"/checkout_sessions/{sid}/complete", json={"payment_data": {"instrument": {"type": "card"}}})
    assert p.receipt is not None
    assert p.receipt.status == "settled" and limits.spent == {"USD": "899"} and seller.completes == 1


@pytest.mark.parametrize("rail", CHECKOUT_RAILS)
def test_a_checkout_opened_before_the_block_is_paid_once_fetched_inside_it(rail):
    """A checkout opened earlier (to see its price) is the one that's paid. Fetched again inside the block, its
    total is known and it's decided; not fetched, it's refused: nothing can decide an unknown total."""
    from support.acp_merchant import BASE as ACP_BASE
    from support.acp_merchant import Merchant
    from support.ucp_business import BASE as UCP_BASE
    from support.ucp_business import Business, instrument

    from linkhash.provo.rails import acp, ucp

    for fetch in (False, True):
        limits = policy(policy_id="trip", max_per_tx={"USD": "1000"})
        if rail == "acp":
            seller = Merchant()
            http = httpx.Client(base_url=ACP_BASE, transport=httpx.MockTransport(seller))
            shop_ = acp.attach(SIGNER, http, policy=limits)
            sid = shop_.post("/checkout_sessions", json={}).json()["id"]
            path, body = f"/checkout_sessions/{sid}", {"payment_data": {"instrument": {"type": "card"}}}
        else:
            seller = Business()
            http = httpx.Client(base_url=UCP_BASE, transport=httpx.MockTransport(seller))
            shop_ = ucp.attach(SIGNER, http, policy=limits)
            sid = shop_.post("/checkout-sessions", json={}).json()["id"]
            path, body = f"/checkout-sessions/{sid}", {"payment": instrument()}
        with payment(agent_name="trip-agent", idempotency_key=f"t-{fetch}", prev_hash=None) as p:
            if fetch:
                shop_.get(path)
                shop_.post(f"{path}/complete", json=body)
            else:
                with pytest.raises(PolicyBlocked, match="create, update or fetch"):
                    shop_.post(f"{path}/complete", json=body)
        assert p.receipt is not None
        assert p.receipt.status == ("settled" if fetch else "policy_blocked")
        assert seller.completes == (1 if fetch else 0)


@needs("ucp_sdk")
def test_ucp_is_decided_at_the_token_s_limit_or_else_the_total():
    from support.ucp_business import BASE, Business, instrument

    from linkhash.provo.rails import ucp

    b = Business()  # 899 USD
    limits = policy(policy_id="trip", max_per_tx={"USD": "500"})
    shop_ = ucp.attach(SIGNER, httpx.Client(base_url=BASE, transport=httpx.MockTransport(b)), policy=limits)
    tokenize = {"usage_limits": {"max_amount": 89900, "currency": "usd"}}
    with payment(agent_name="trip-agent", idempotency_key="ticket", prev_hash=None) as p:
        c = shop_.post("/checkout-sessions", json={}).json()
        with pytest.raises(PolicyBlocked, match="per_tx_cap"):  # before the token is issued
            binding = {"type": "dev.ucp.shopping.checkout", "id": c["id"]}
            shop_.post("https://tokenizer.example/ucp/tokenize", json={"binding": binding, **tokenize})
    assert p.receipt is not None
    assert b.completes == 0 and p.receipt.status == "policy_blocked"

    with payment(agent_name="trip-agent", idempotency_key="ticket-2", prev_hash=p.receipt.receipt_hash) as q:
        c = shop_.post("/checkout-sessions", json={}).json()  # no token limit: the total is decided at complete
        with pytest.raises(PolicyBlocked, match="per_tx_cap"):
            shop_.post(f"/checkout-sessions/{c['id']}/complete", json={"payment": instrument()})
    assert q.receipt is not None
    assert b.completes == 0 and q.receipt.status == "policy_blocked"

    b.total = 30000  # 300 USD: within the limit
    with payment(agent_name="trip-agent", idempotency_key="ticket-3", prev_hash=q.receipt.receipt_hash) as r:
        c = shop_.post("/checkout-sessions", json={}).json()
        shop_.post(f"/checkout-sessions/{c['id']}/complete", json={"payment": instrument()})
    assert r.receipt is not None
    assert b.completes == 1 and r.receipt.status == "settled"
    chain = [d(x.receipt) for x in (p, q, r)]
    report = verify(chain, [SIGNER.public_key()], checks=[ucp.UCPChecks()])
    assert report.ok, report.error
