"""The ACP adapter, offline: an in-memory merchant (httpx.MockTransport) that
answers as the 2026-04-17 spec says, in each way a checkout can end."""

import asyncio
import json

import pytest

httpx = pytest.importorskip("httpx")

from support.acp_merchant import BASE, Merchant  # noqa: E402
from support.values import present  # noqa: E402

from linkhash.provo import NO_POLICY, LocalSigner, payment, verify  # noqa: E402
from linkhash.provo.rails.acp import ACPChecks, aresolve, attach, resolve  # noqa: E402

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


def test_each_ending_and_one_chain(merchant):
    signer = LocalSigner(SEED)
    chain, prev = [], None
    for mode in ["ok", "auth", "declined", "bad", "inflight", "error", "lost"]:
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
