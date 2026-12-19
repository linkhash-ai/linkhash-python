"""A checkout paid or quoted through an attached httpx.AsyncClient (UCP, ACP) with a policy engine given by its
address: the engine's verdict is awaited, so the event loop goes on with its other work while the engine takes its
time. So it is for a Stripe token's step, which decides the token's limit before it's issued, and for the user's
mandates under UCP's AP2 extension (ucp.amandates). A card is sync: from an event loop it's paid on a thread.
Against a stand-in engine over HTTP that is slow to answer, and in-memory sellers."""

import asyncio
from collections.abc import Awaitable

import pytest

pytest.importorskip("ucp_sdk", reason="install with: uv run --group rails ...")
httpx = pytest.importorskip("httpx")

from support.acp_merchant import BASE as ACP_BASE  # noqa: E402
from support.acp_merchant import Merchant  # noqa: E402
from support.policy_engine_stand_in import PolicyEngine  # noqa: E402
from support.ucp_business import BASE as UCP_BASE  # noqa: E402
from support.ucp_business import UCP_AGENT, Business, instrument  # noqa: E402
from support.values import present  # noqa: E402

from linkhash import provo  # noqa: E402
from linkhash.provo import LocalSigner, payment, policy  # noqa: E402
from linkhash.provo.rails import acp, ucp  # noqa: E402

SEED = bytes(range(32))
SLOW = 0.3  # seconds the engine takes over each verdict
TURNS = 15  # other work sleeps 0.01 s a turn: a loop held for the verdict gives it almost none in that time


@pytest.fixture
def engine():
    e = PolicyEngine(
        receipt_key=LocalSigner(SEED), instruments={"card": {"rails": ["ucp", "acp", "card"], "reference": None}}
    )
    yield e
    e.close()


@pytest.fixture
def limits(engine, tmp_path):
    return policy(
        url=engine.url,
        enrollment_token=engine.token(),
        instance_key=tmp_path / "instance.json",
        instrument="card",
    )


async def turns_while[T](working: Awaitable[T]) -> tuple[T, int]:
    """(what working returned, how many times other work on the same loop got its turn meanwhile)."""
    turns = 0

    async def other_work():
        nonlocal turns
        while True:
            await asyncio.sleep(0.01)
            turns += 1

    other = asyncio.create_task(other_work())
    try:
        return await working, turns
    finally:
        other.cancel()


def decided_by_the_engine(p) -> bool:
    decisions = present(p.receipt).to_dict()["verdict"]["decisions"]
    return any(d["kind"] == "allow" and d["policyMode"] == "enforce" for d in decisions)


def test_a_ucp_checkout_s_loop_goes_on_while_the_engine_takes_its_time(engine, limits):
    async def go():
        shop = ucp.attach(
            LocalSigner(SEED),
            httpx.AsyncClient(base_url=UCP_BASE, headers=UCP_AGENT, transport=httpx.MockTransport(Business())),
            policy=limits,
        )
        c = (
            await shop.post("/checkout-sessions", json={"line_items": [{"item": {"id": "pass"}, "quantity": 1}]})
        ).json()
        engine.slow = SLOW
        quoted, quote_turns = await turns_while(ucp.aquote(shop, c["id"]))

        async def pay():
            with payment(agent_name="trip-agent", idempotency_key="k1", prev_hash=None) as p:
                await shop.get(f"/checkout-sessions/{c['id']}")  # its total, seen inside the block
                await shop.post(f"/checkout-sessions/{c['id']}/complete", json={"payment": instrument()})
            return p

        paid, turns = await turns_while(pay())
        return paid, turns, quoted, quote_turns

    paid, turns, quoted, quote_turns = asyncio.run(go())
    assert present(paid.receipt).to_dict()["outcome"]["status"] == "settled" and decided_by_the_engine(paid)
    assert turns >= TURNS
    assert quoted.verdict is not None and quote_turns >= TURNS


def test_an_acp_checkout_s_loop_goes_on_while_the_engine_takes_its_time(engine, limits):
    async def go():
        shop = acp.attach(
            LocalSigner(SEED),
            httpx.AsyncClient(base_url=ACP_BASE, transport=httpx.MockTransport(Merchant())),
            policy=limits,
        )
        session = (await shop.post("/checkout_sessions", json={"items": [{"id": "pass", "quantity": 1}]})).json()
        engine.slow = SLOW
        quoted, quote_turns = await turns_while(acp.aquote(shop, session["id"]))

        async def pay():
            data = {"handler_id": "stripe", "instrument": {"type": "card", "credential": {"type": "spt", "token": "t"}}}
            with payment(agent_name="trip-agent", idempotency_key="k1", prev_hash=None) as p:
                await shop.get(f"/checkout_sessions/{session['id']}")  # its total, seen inside the block
                await shop.post(f"/checkout_sessions/{session['id']}/complete", json={"payment_data": data})
            return p

        paid, turns = await turns_while(pay())
        return paid, turns, quoted, quote_turns

    paid, turns, quoted, quote_turns = asyncio.run(go())
    assert present(paid.receipt).to_dict()["outcome"]["status"] == "settled" and decided_by_the_engine(paid)
    assert turns >= TURNS
    assert quoted.verdict is not None and quote_turns >= TURNS


def test_a_stripe_token_s_step_awaits_the_engine_before_the_token_is_issued(engine, limits):
    """ucp.issue_shared_payment_token and acp.issue_shared_payment_token, through an async client: the token's limit
    is decided before Stripe is asked, and the loop goes on while the engine decides it."""
    pytest.importorskip("stripe", reason="install with: uv run --group rails ...")
    from support.stripe_tokens import HANDLER, SELLER, StripeTokens

    stripe = StripeTokens()

    async def go():
        b = Business()
        b.handlers = {"com.stripe.payments": [HANDLER]}  # its checkouts name its Stripe profile
        shop = ucp.attach(
            LocalSigner(SEED), httpx.AsyncClient(headers=UCP_AGENT, transport=httpx.MockTransport(b)), policy=limits
        )
        step = ucp.issue_shared_payment_token(shop, base_url=stripe.url, key="sk_test_agent", payment_method="pm_1")
        cart = {"line_items": [{"item": {"id": "fares"}, "quantity": 1}], "payment": instrument()}
        engine.slow = SLOW
        paying = provo.apay(
            UCP_BASE,
            rails=[shop],
            options=provo.ucp(cart=cart, credential=step),
            agent_name="trip-agent",
            idempotency_key="k1",
            prev_hash=None,
        )
        ucp_paid = await turns_while(paying)
        engine.slow = 0
        seller = acp.attach(
            LocalSigner(SEED), httpx.AsyncClient(transport=httpx.MockTransport(Merchant())), policy=limits
        )
        step = acp.issue_shared_payment_token(
            seller, base_url=stripe.url, key="sk_test_agent", payment_method="pm_1", merchant=SELLER
        )
        engine.slow = SLOW
        paying = provo.apay(
            ACP_BASE,
            rails=[seller],
            options=provo.acp(cart={"items": []}, credential=step),
            agent_name="trip-agent",
            idempotency_key="k2",
            prev_hash=None,
        )
        return ucp_paid, await turns_while(paying)

    try:
        paid = asyncio.run(go())
    finally:
        stripe.server.shutdown()
        stripe.server.server_close()
    for p, turns in paid:
        assert present(p.receipt).to_dict()["outcome"]["status"] == "settled" and decided_by_the_engine(p)
        assert turns >= TURNS
    assert len(stripe.issued) == 2


def test_the_user_s_mandates_are_closed_with_the_engine_awaited(engine, limits):
    """ucp.amandates(): ucp.mandates() for an event loop. The same two closed mandates, and the loop goes on while the
    engine decides the checkout."""
    pytest.importorskip("ap2", reason="install with: uv run --group ap2 ...")
    from support.ap2_bank import AGENT, BANK, budget, issue
    from support.ucp_ap2 import CREDENTIAL_PROVIDER, SignedBusiness, checkout_mandate, shop_jwk

    from linkhash.provo.mandates.ap2 import mandate

    async def go():
        b = SignedBusiness(1000)
        shop = ucp.attach(
            LocalSigner(SEED),
            httpx.AsyncClient(base_url=UCP_BASE, transport=httpx.MockTransport(b)),
            policy=limits,
            business_keys=[shop_jwk(b.key)],
        )
        allowed = checkout_mandate(b.merchant)
        with (
            mandate(issue(budget(500)), issuer_key=BANK, agent_key=AGENT, checkout_mandate=allowed),
            payment(agent_name="trip-agent", idempotency_key="k1", prev_hash=None) as p,
        ):
            c = (await shop.post("/checkout-sessions", json={})).json()
            engine.slow = SLOW
            sent, turns = await turns_while(ucp.amandates(shop, c, credential_provider=CREDENTIAL_PROVIDER))
            decided = provo.decided()
        return sent, turns, decided, p

    sent, turns, decided, _ = asyncio.run(go())
    assert sent["checkout_mandate"] and sent["payment_mandate"]
    assert present(present(decided).intent)["mandate"] == sent["payment_mandate"]
    assert turns >= TURNS


def test_a_card_is_paid_from_an_event_loop_on_a_thread(engine, limits):
    """Cards are sync (the issuers' calls and the policy's): from asyncio, asyncio.to_thread(provo.pay, ...) pays one
    off the loop, which goes on while the engine decides it. The payment() block is the thread's own."""
    stripe_sdk = pytest.importorskip("stripe", reason="install with: uv run --group rails ...")
    from support.stripe_issuing import FakeIssuing

    from linkhash.provo.rails.card.stripe import attach

    issuing = FakeIssuing()
    cards = attach(LocalSigner(SEED), stripe_sdk.StripeClient("sk_test_fake", http_client=issuing), policy=limits)
    card_id = issuing.own_card(120000)

    async def go():
        engine.slow = SLOW
        paying = asyncio.to_thread(
            provo.pay,
            "https://air.example/checkout",
            rails=[cards],
            options=provo.card(card_id, charge=issuing.charge, merchant="Example Air"),
            agent_name="trip-agent",
            idempotency_key="k1",
            prev_hash=None,
        )
        return await turns_while(paying)

    paid, turns = asyncio.run(go())
    assert present(paid.receipt).to_dict()["outcome"]["status"] == "settled" and decided_by_the_engine(paid)
    assert turns >= TURNS
