"""The ACP adapter, offline: an in-memory merchant (httpx.MockTransport) that
answers as the 2026-04-17 spec says, in each way a checkout can end."""

import asyncio
import contextlib
import json
from typing import Any

import pytest

httpx = pytest.importorskip("httpx")

from support.acp_merchant import BASE, Merchant  # noqa: E402
from support.values import present  # noqa: E402

from linkhash.provo import NO_POLICY, LocalSigner, payment, verify  # noqa: E402
from linkhash.provo.rails.acp import ACPChecks, aresolve, attach, delegate_payment, resolve  # noqa: E402

SEED = bytes(range(32))


@pytest.fixture
def merchant():
    return Merchant()


def paid(m, *, key="k1", prev=None, delegate=True, mandate=None, cancel=False):
    shop = attach(
        LocalSigner(SEED), httpx.AsyncClient(base_url=BASE, transport=httpx.MockTransport(m)), policy=NO_POLICY
    )

    async def go():
        session = (await shop.post("/checkout_sessions", json={"items": [{"id": "pass", "quantity": 1}]})).json()
        with payment(agent_name="trip-agent", idempotency_key=key, prev_hash=prev, mandate_ref=mandate) as p:
            if delegate:
                await shop.post(
                    "/agentic_commerce/delegate_payment",
                    json={
                        "payment_method": {"type": "card", "number": "4242424242424242"},
                        "allowance": {
                            "reason": "one_time",
                            "max_amount": 89900,
                            "currency": "usd",
                            "checkout_session_id": session["id"],
                            "merchant_id": "conf-shop",
                            "expires_at": "2099-01-01T00:00:00Z",
                        },
                    },
                )
            try:
                if cancel:
                    await shop.post(f"/checkout_sessions/{session['id']}/cancel", json={})
                else:
                    await shop.post(
                        f"/checkout_sessions/{session['id']}/complete",
                        json={
                            "payment_data": {
                                "handler_id": "stripe",
                                "instrument": {"type": "card", "credential": {"type": "spt", "token": "spt_secret"}},
                            }
                        },
                    )
            except httpx.ReadTimeout:
                pass
        return p

    return asyncio.run(go())


def checkout(m, *, key="k1", prev=None, delegate=True, mandate=None, cancel=False):
    return paid(m, key=key, prev=prev, delegate=delegate, mandate=mandate, cancel=cancel).receipt


def test_a_completed_checkout(merchant):
    r = present(checkout(merchant, mandate="ap2:cart:conf-899")).to_dict()
    assert r["outcome"]["status"] == "settled" and r["railReference"] == "ord_1"
    assert r["amountSettled"] == {"amount": "899", "currency": "USD"}
    assert r["outcome"]["finalityClass"] == "reversible_window"
    assert r["intent"]["maxMoney"] == {"amount": "899", "currency": "USD"}  # the delegated allowance
    assert r["intent"]["to"] == {"url": f"{BASE}/checkout_sessions/cs_1", "merchantId": "conf-shop"}
    assert r["intent"]["mandateRef"] == "ap2:cart:conf-899"
    assert r["offer"]["offerRef"] == "cs_1" and r["railDetail"]["orderId"] == "ord_1"
    assert {k: r["offer"][k] for k in ("amount", "expires", "network", "payTo")} == {  # PRF's offer fields
        "amount": {"amount": "899", "currency": "USD"},
        "expires": "2099-01-01T00:00:00Z",  # the session's expires_at
        "network": None,  # a checkout settles on no network of its own
        "payTo": "conf-shop",  # the merchant the allowance names
    }
    assert (r["railDetail"]["currency"], r["railDetail"]["totalMinor"]) == ("usd", 89900)
    assert merchant.seen_keys == ["k1"]  # Provo set the Idempotency-Key ACP requires
    text = json.dumps(r)
    assert "secret" not in text and "4242424242424242" not in text  # never the token, never a card number
    assert r["railDetail"]["paymentMethodType"] == "card"  # with what (display details only, when sent)


@pytest.mark.parametrize("paying", [False, True])
def test_every_request_carries_the_headers_acp_requires(paying):
    """ACP requires an Idempotency-Key on every POST and an API-Version on every request, and a merchant may refuse one
    without. Catches a checkout that can't be opened there, and a header of yours replaced."""
    seen: list = []

    def answer(request):
        seen.append(request)
        return httpx.Response(200, json={"id": "cs_1", "status": "ready_for_payment", "currency": "usd", "totals": []})

    http = httpx.Client(base_url=BASE, transport=httpx.MockTransport(answer))
    shop = attach(LocalSigner(SEED), http, policy=NO_POLICY)
    with payment(agent_name="a", idempotency_key="k1", prev_hash=None) if paying else contextlib.nullcontext():
        shop.post("/checkout_sessions", json={})
        shop.post("/checkout_sessions", json={})  # another checkout, not that one's repeat
        shop.post("/checkout_sessions/cs_1", json={})
        shop.post("/agentic_commerce/delegate_payment", json={})
        shop.get("/checkout_sessions/cs_1")
        shop.post("/checkout_sessions", json={}, headers={"Idempotency-Key": "mine", "API-Version": "2099-01-01"})
        shop.get("/elsewhere")
    *made, read, own, other = [(r.headers.get("Idempotency-Key"), r.headers.get("API-Version")) for r in seen]
    assert len({key for key, _ in made}) == 4 and all(key and version == "2026-04-17" for key, version in made)
    assert read == (None, "2026-04-17") and own == ("mine", "2099-01-01") and other == (None, None)


@pytest.mark.parametrize("handlers", [(), ("stripe",), ("adyen", "stripe")])
def test_a_delegated_token_names_the_one_handler_the_session_has(handlers):
    """ACP requires complete's payment_data to name the payment handler. Catches a session's only handler left unnamed,
    one picked where the choice is yours, and your own replaced."""
    psp = httpx.Client(base_url=BASE, transport=httpx.MockTransport(lambda r: httpx.Response(201, json={"id": "vt"})))
    named = [{"id": f"h_{name}", "psp": name} for name in handlers]
    session = {
        "id": "cs_1",
        "currency": "usd",
        "totals": [{"type": "total", "amount": 100}],
        "capabilities": {"payment": {"handlers": named}},
    }
    card = {"type": "card"}
    step: Any = delegate_payment(psp, payment_method=card, merchant_id="shop")
    assert step(session).get("handler_id") == ("h_stripe" if len(handlers) == 1 else None)
    mine: Any = delegate_payment(psp, payment_method=card, merchant_id="shop", payment_data={"handler_id": "mine"})
    assert mine(session)["handler_id"] == "mine"


@pytest.mark.parametrize("yours", [None, "2099-01-01"])
def test_resolving_asks_in_the_version_acp_requires(merchant, yours):
    """Through a client that isn't attached, as resolve() takes. Catches the merchant refusing the question."""
    merchant.mode = "lost"
    unknown = present(checkout(merchant))
    asked = []

    def answer(request):
        asked.append(request.headers.get("API-Version"))
        return httpx.Response(500)

    headers = {"API-Version": yours} if yours else {}
    signer, transport = LocalSigner(SEED), httpx.MockTransport(answer)
    resolve(unknown, prev_hash=None, signer=signer, http=httpx.Client(transport=transport, headers=headers))
    http = httpx.AsyncClient(transport=transport, headers=headers)
    asyncio.run(aresolve(unknown, prev_hash=None, signer=signer, http=http))
    assert asked == [yours or "2026-04-17"] * 2


def test_each_ending_and_one_chain(merchant):
    signer = LocalSigner(SEED)
    chain, prev = [], None
    for mode in ["ok", "auth", "declined", "bad", "inflight", "error", "processing", "lost"]:
        m = Merchant()
        m.mode = mode
        r = checkout(m, key=f"k-{mode}", prev=prev)
        assert r is not None
        chain.append(r.to_dict())
        prev = r.receipt_hash
    got = [(r["outcome"]["status"], (r["outcome"].get("error") or {}).get("code")) for r in chain]
    assert got == [
        ("settled", None),
        ("pending", None),  # 3-D Secure: the buyer must act
        ("failed", "counterparty_rejected"),  # payment_declined
        ("failed", "validation_failed"),  # a protocol error: nothing charged
        ("settlement_unknown", "timeout"),  # the original complete is still running
        ("settlement_unknown", "rail_unavailable"),  # 5xx after complete: it may have charged
        ("settlement_unknown", "rail_unavailable"),  # processing_error, with a 4xx: it may have charged too
        ("settlement_unknown", "rail_unavailable"),  # no reply (the block caught the timeout, so its cause is unseen)
    ]
    assert chain[1]["outcome"]["pendingReason"] == "payer_action"
    assert chain[1]["outcome"]["actionDescriptor"]["type"] == "3ds"
    report = verify(chain, [signer.public_key()], checks=[ACPChecks()])
    assert report.ok, report.error


def test_cancel_and_no_checkout(merchant):
    r = present(checkout(merchant, cancel=True)).to_dict()
    assert r["outcome"]["status"] == "cancelled" and merchant.completes == 0

    async def browse():
        shop = attach(
            LocalSigner(SEED),
            httpx.AsyncClient(base_url=BASE, transport=httpx.MockTransport(merchant)),
            policy=NO_POLICY,
        )
        with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
            await shop.post("/checkout_sessions", json={})
        return p.receipt

    assert asyncio.run(browse()) is None  # shopping isn't paying


@pytest.mark.parametrize("status", ["completed", "complete_in_progress", None])
def test_a_cancel_the_merchant_didn_t_make_isn_t_recorded_as_cancelled(merchant, status):
    """Catches a cancel taken as done from its HTTP status alone, when the session says its order was placed (or doesn't
    say that it's canceled)."""
    merchant.uncanceled = merchant.session(status, order=status == "completed") if status else {}
    r = present(checkout(merchant, cancel=True)).to_dict()
    o = r["outcome"]
    assert (o["status"], o["error"]["code"]) == ("failed", "validation_failed")
    assert o["error"]["message"] == "the merchant didn't confirm the cancel"


def test_resolve_asks_the_merchant_again():
    signer = LocalSigner(SEED)
    m = Merchant()
    m.mode = "error"
    unknown = checkout(m, mandate="ap2:cart:conf-899")
    assert unknown is not None
    assert unknown.status == "settlement_unknown"
    client = httpx.Client(transport=httpx.MockTransport(m))
    assert resolve(unknown, prev_hash=unknown.receipt_hash, signer=signer, http=client) is None  # still working
    m.state = "completed"
    done = present(resolve(unknown, prev_hash=unknown.receipt_hash, signer=signer, http=client)).to_dict()
    assert done["outcome"]["status"] == "settled" and done["railReference"] == "ord_1"
    assert done["railDetail"]["resolvesReceiptId"] == unknown.receipt_id
    assert done["intent"] == unknown.to_dict()["intent"] and done["intent"]["mandateRef"] == "ap2:cart:conf-899"
    assert m.completes == 1  # never paid again
    report = verify([unknown.to_dict(), done], [signer.public_key()], checks=[ACPChecks()])
    assert report.ok, report.error

    async def via_async():
        assert unknown is not None
        return await aresolve(
            unknown,
            prev_hash=unknown.receipt_hash,
            signer=signer,
            http=httpx.AsyncClient(transport=httpx.MockTransport(m)),
        )

    assert present(asyncio.run(via_async())).status == "settled"


def test_a_status_the_spec_doesn_t_define_leaves_the_payment_open():
    """After complete, a session status ACP's spec (2026-04-17) doesn't define can't say whether the order was
    placed: settlement_unknown, and resolve() asks the merchant again."""
    signer = LocalSigner(SEED)
    m = Merchant()
    m.mode = "unknown"
    unknown = checkout(m)
    assert unknown is not None
    o = unknown.to_dict()["outcome"]
    assert (o["status"], o["error"]["code"]) == ("settlement_unknown", "rail_unavailable")
    client = httpx.Client(transport=httpx.MockTransport(m))
    assert resolve(unknown, prev_hash=unknown.receipt_hash, signer=signer, http=client) is None  # still can't tell
    m.state = "completed"
    done = present(resolve(unknown, prev_hash=unknown.receipt_hash, signer=signer, http=client)).to_dict()
    assert done["outcome"]["status"] == "settled" and m.completes == 1


@pytest.mark.parametrize("status", ["incomplete", "not_ready_for_payment", "ready_for_payment"])
def test_a_status_in_which_complete_placed_no_order_is_failed(status):
    from linkhash.provo.rails.acp import session_outcome

    assert session_outcome({"id": "cs_1", "status": status}, None, {}).status.value == "failed"


def test_checks_catch_an_allowance_for_another_session(merchant):
    signer = LocalSigner(SEED)
    r = present(checkout(merchant)).to_dict()
    r["railDetail"]["allowanceSessionId"] = "cs_other"
    from linkhash.provo import seal

    body = {k: v for k, v in r.items() if k not in ("prevReceiptHash", "receiptHash", "signature")}
    forged = seal(body, None, signer)
    report = verify([forged], [signer.public_key()], checks=[ACPChecks()])
    assert report.error is not None
    assert not report.ok and "another checkout session" in report.error


def test_a_sync_client_works_the_same(merchant):
    shop = attach(
        LocalSigner(SEED), httpx.Client(base_url=BASE, transport=httpx.MockTransport(merchant)), policy=NO_POLICY
    )
    s = shop.post("/checkout_sessions", json={}).json()
    with payment(agent_name="a", idempotency_key="sync-1", prev_hash=None) as p:
        shop.post(
            f"/checkout_sessions/{s['id']}/complete", json={"payment_data": {}}, headers={"Idempotency-Key": "mine"}
        )
    assert p.receipt is not None
    assert p.receipt.status == "settled" and merchant.seen_keys == ["mine"]  # yours is kept


def test_a_decline_over_the_delegated_allowance_is_the_agents_own_limit():
    """ACP has no code for "over the allowance": a decline of a total over the allowance the agent delegated is
    limit_exceeded, from the receipt's own amounts; within the allowance, the merchant's own refusal."""
    from linkhash.provo.rails.acp import session_outcome

    declined = {
        "status": "ready_for_payment",  # as ACP answers a declined complete: no order placed
        "currency": "usd",
        "totals": [{"type": "total", "amount": 60000}],
        "messages": [{"type": "error", "code": "payment_declined", "content": "declined"}],
    }
    allowance = {"allowanceMaxMinor": 10000, "allowanceCurrency": "usd"}
    over = session_outcome(declined, None, dict(allowance))
    assert over.error is not None
    assert over.error.message is not None
    assert over.error.code.value == "limit_exceeded" and "allowance (10000)" in over.error.message
    within = session_outcome(declined, None, {**allowance, "allowanceMaxMinor": 60000})
    assert within.error is not None
    assert within.error.code.value == "counterparty_rejected"
    assert present(session_outcome(declined, None, {}).error).code.value == "counterparty_rejected"  # no allowance seen


def test_your_own_block_gets_its_reply_from_the_rail():
    """In your own payment() block, ACP fills in p.response from complete's reply it saw: nothing to set. Catches
    p.response left empty (no reply) unless you set it."""
    p = paid(Merchant())
    assert p.response.status_code == 200 and p.response.json()["status"] == "completed"


def test_an_allowance_decided_for_one_session_completes_no_other(merchant):
    """The policy decided one session's allowance: a complete of another session is refused, unsent. Catches what was
    allowed for one checkout paying another, whatever that one's total."""
    from linkhash.provo import PolicyBlocked, policy

    shop = attach(
        LocalSigner(SEED),
        httpx.Client(base_url=BASE, transport=httpx.MockTransport(merchant)),
        policy=policy(policy_id="t", max_per_tx={"USD": "10"}),
    )
    allowance = {"max_amount": 500, "currency": "usd", "checkout_session_id": "cs_small"}
    body = {"payment_method": {"type": "card"}, "allowance": allowance}
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        shop.post("/checkout_sessions", json={})  # cs_1, at 899 USD
        shop.post("/agentic_commerce/delegate_payment", json=body)  # 5 USD, for another session: allowed
        with pytest.raises(PolicyBlocked, match="the delegated allowance is for cs_small, not cs_1"):
            shop.post("/checkout_sessions/cs_1/complete", json={"payment_data": {}})
    assert merchant.completes == 0 and present(p.receipt).status == "policy_blocked"
