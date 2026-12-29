"""The UCP adapter, offline: an in-memory business (httpx.MockTransport) that
answers as UCP's checkout REST binding (2026-08-25) says, in each way a
checkout can end, plus a tokenizer that binds a token to the checkout with a
usage limit (as Stripe's com.stripe.payments handler does)."""

import asyncio
import contextlib
import json
import logging

import pytest

pytest.importorskip("ucp_sdk", reason="install with: uv run --group rails ...")
httpx = pytest.importorskip("httpx")

from support.ucp_business import BASE, UCP_AGENT, Business, instrument  # noqa: E402
from support.values import present  # noqa: E402

from linkhash.provo import NO_POLICY, LocalSigner, payment, seal, verify  # noqa: E402
from linkhash.provo.rails.ucp import UCPChecks, aresolve, aresolve_mcp, attach, attach_mcp, resolve  # noqa: E402

SEED = bytes(range(32))


@pytest.fixture
def business():
    return Business()


def paid(b, *, key="k1", prev=None, tokenize=True, mandate=None, cancel=False):
    shop = attach(
        LocalSigner(SEED),
        httpx.AsyncClient(base_url=BASE, headers=UCP_AGENT, transport=httpx.MockTransport(b)),
        policy=NO_POLICY,
    )

    async def go():
        c = (
            await shop.post("/checkout-sessions", json={"line_items": [{"item": {"id": "pass"}, "quantity": 1}]})
        ).json()
        with payment(agent_name="trip-agent", idempotency_key=key, prev_hash=prev, mandate_ref=mandate) as p:
            if tokenize:
                await shop.post(
                    "https://tokenizer.example/ucp/tokenize",
                    json={
                        "credential": {"type": "pan", "number": "4242424242424242"},
                        "binding": {"type": "dev.ucp.shopping.checkout", "id": c["id"]},
                        "usage_limits": {"max_amount": 89900, "currency": "usd"},
                    },
                )
            try:
                if cancel:
                    await shop.post(f"/checkout-sessions/{c['id']}/cancel", json={})
                else:
                    await shop.post(f"/checkout-sessions/{c['id']}/complete", json={"payment": instrument()})
            except httpx.ReadTimeout:
                pass
        return p

    return asyncio.run(go())


def checkout(b, *, key="k1", prev=None, tokenize=True, mandate=None, cancel=False):
    return paid(b, key=key, prev=prev, tokenize=tokenize, mandate=mandate, cancel=cancel).receipt


def test_a_canceled_payment_s_receipt_names_the_cancellation(business):
    """A payment whose task is canceled (or Ctrl-C) while complete waits for the business's reply still gets its
    receipt, which names what stopped it. Catches a block that sees only Exceptions, so that a cancellation reads
    as if nothing had stopped it."""
    made = {}

    async def go():
        arrived = asyncio.Event()

        async def slow(request):  # the business has the complete, and hasn't answered yet
            if request.url.path.endswith("/complete"):
                arrived.set()
                await asyncio.Event().wait()
            return business(request)

        shop = attach(
            LocalSigner(SEED),
            httpx.AsyncClient(base_url=BASE, headers=UCP_AGENT, transport=httpx.MockTransport(slow)),
            policy=NO_POLICY,
        )

        async def paying():
            with payment(agent_name="trip-agent", idempotency_key="k1", prev_hash=None) as p:
                made["p"] = p
                c = (await shop.post("/checkout-sessions", json={})).json()
                await shop.post(f"/checkout-sessions/{c['id']}/complete", json={"payment": instrument()})

        task = asyncio.create_task(paying())
        await arrived.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(go())
    out = made["p"].receipt.to_dict()["outcome"]
    assert out["status"] == "settlement_unknown"
    assert out["error"]["message"] == "no reply to complete, which may have reached the business (CancelledError)"


def test_a_completed_checkout(business):
    r = present(checkout(business, mandate="ap2:cart:conf-899")).to_dict()
    assert r["outcome"]["status"] == "settled" and r["railReference"] == "ord_1"
    assert r["amountSettled"] == {"amount": "899", "currency": "USD"}
    assert r["outcome"]["finalityClass"] == "reversible_window"
    assert r["intent"]["maxMoney"] == {"amount": "899", "currency": "USD"}  # the token's usage limit
    assert r["intent"]["to"] == {"url": f"{BASE}/checkout-sessions/chk_1"}
    assert r["intent"]["mandateRef"] == "ap2:cart:conf-899"
    assert r["offer"]["offerRef"] == "chk_1"
    assert {k: r["offer"][k] for k in ("amount", "expires", "network")} == {
        "amount": {"amount": "899", "currency": "USD"},
        "expires": "2099-01-01T00:00:00Z",  # the checkout's expires_at
        "network": None,  # a checkout settles on no network of its own
    }
    d = r["railDetail"]
    assert (d["currency"], d["totalMinor"]) == ("USD", 89900)
    assert d["orderId"] == "ord_1" and d["orderUrl"] == "https://shop.example/orders/ord_1"
    assert (d["handlerId"], d["instrumentType"], d["credentialType"]) == (
        "stripe_payments",
        "card",
        "stripe_payment_token",
    )
    assert (d["tokenBindingId"], d["tokenMaxMinor"], d["ucpVersion"]) == ("chk_1", 89900, "2026-08-25")
    assert business.seen_keys == ["k1"]  # Provo set the Idempotency-Key UCP requires
    assert (d["instrumentBrand"], d["instrumentLast4"]) == ("visa", "4242")  # with what: display details only
    assert d["business"] == r["offer"]["payTo"] == "https://shop.example"  # whom: the business, by its origin
    text = json.dumps(r)
    assert "spt_secret" not in text and "4242424242424242" not in text  # never the token, never a card number


def test_without_a_token_limit_the_most_is_the_total(business):
    r = present(checkout(business, tokenize=False)).to_dict()
    assert r["outcome"]["status"] == "settled" and r["intent"]["maxMoney"] == {"amount": "899", "currency": "USD"}


def test_each_ending_and_one_chain():
    signer = LocalSigner(SEED)
    chain, prev = [], None
    modes = ["ok", "async", "escalate", "3ds", "declined", "gone", "bad", "conflict", "error", "busy", "lost"]
    for mode in modes:
        b = Business()
        b.mode = mode
        r = checkout(b, key=f"k-{mode}", prev=prev)
        assert r is not None
        chain.append(r.to_dict())
        prev = r.receipt_hash
    got = [(r["outcome"]["status"], (r["outcome"].get("error") or {}).get("code")) for r in chain]
    assert got == [
        ("settled", None),
        ("pending", None),  # complete_in_progress: the business is working
        ("pending", None),  # requires_escalation: the buyer must review
        ("pending", None),  # a 3-D Secure challenge
        ("failed", "counterparty_rejected"),  # payment_failed
        ("failed", "counterparty_rejected"),  # no checkout left: item_unavailable
        ("failed", "validation_failed"),  # 401: not processed
        ("failed", "validation_failed"),  # 409: the key was reused with another payload
        ("settlement_unknown", "rail_unavailable"),  # 503 after complete: it may have charged
        ("settlement_unknown", "rail_unavailable"),  # 429: too busy to say whether it did
        ("settlement_unknown", "rail_unavailable"),  # no reply
    ]
    pending = {m: chain[i]["outcome"] for i, m in enumerate(modes) if chain[i]["outcome"]["status"] == "pending"}
    assert pending["async"]["pendingReason"] == "counterparty"
    assert pending["escalate"]["pendingReason"] == "payer_action"
    assert pending["escalate"]["actionDescriptor"] == {
        "type": "escalation",
        "url": "https://shop.example/checkout/chk_1",
    }
    assert pending["3ds"]["actionDescriptor"] == {"type": "3ds", "url": "https://pay.example/3ds/1"}
    assert chain[4]["railDetail"]["messageCode"] == "payment_failed"
    assert chain[4]["railDetail"]["messageSeverity"] == "recoverable"
    report = verify(chain, [signer.public_key()], checks=[UCPChecks()])
    assert report.ok, report.error


def test_cancel_and_no_checkout(business):
    r = present(checkout(business, cancel=True, tokenize=False)).to_dict()
    assert r["outcome"]["status"] == "cancelled" and business.completes == 0

    async def browse():
        shop = attach(
            LocalSigner(SEED),
            httpx.AsyncClient(base_url=BASE, transport=httpx.MockTransport(business)),
            policy=NO_POLICY,
        )
        with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
            c = (await shop.post("/checkout-sessions", json={})).json()
            await shop.get(f"/checkout-sessions/{c['id']}")
        return p.receipt

    assert asyncio.run(browse()) is None  # shopping isn't paying


def test_resolve_asks_the_business_again():
    signer = LocalSigner(SEED)
    b = Business()
    b.mode = "error"
    unknown = checkout(b)
    assert unknown is not None
    assert unknown.status == "settlement_unknown"
    client = httpx.Client(transport=httpx.MockTransport(b))
    assert resolve(unknown, prev_hash=unknown.receipt_hash, signer=signer, http=client) is None  # still working
    b.state = "completed"
    done = present(resolve(unknown, prev_hash=unknown.receipt_hash, signer=signer, http=client)).to_dict()
    assert done["outcome"]["status"] == "settled" and done["railReference"] == "ord_1"
    assert done["railDetail"]["resolvesReceiptId"] == unknown.receipt_id
    assert done["railDetail"]["resolvesVia"] == "merchant_query"
    assert b.completes == 1  # never paid again
    report = verify([unknown.to_dict(), done], [signer.public_key()], checks=[UCPChecks()])
    assert report.ok, report.error

    async def via_async():
        assert unknown is not None
        return await aresolve(
            unknown,
            prev_hash=unknown.receipt_hash,
            signer=signer,
            http=httpx.AsyncClient(transport=httpx.MockTransport(b)),
        )

    assert present(asyncio.run(via_async())).status == "settled"


def test_a_status_the_spec_doesn_t_define_leaves_the_payment_open():
    """After complete, a checkout status UCP's spec (2026-08-25) doesn't define can't say whether the order was
    placed: settlement_unknown, and resolve() asks the business again."""
    signer = LocalSigner(SEED)
    b = Business()
    b.mode = "unknown"
    unknown = checkout(b)
    assert unknown is not None
    o = unknown.to_dict()["outcome"]
    assert (o["status"], o["error"]["code"], o["error"]["retryAction"]) == (
        "settlement_unknown",
        "rail_unavailable",
        "reconcile_first",
    )
    client = httpx.Client(transport=httpx.MockTransport(b))
    assert resolve(unknown, prev_hash=unknown.receipt_hash, signer=signer, http=client) is None  # still can't tell
    b.state = "completed"
    done = present(resolve(unknown, prev_hash=unknown.receipt_hash, signer=signer, http=client)).to_dict()
    assert done["outcome"]["status"] == "settled" and b.completes == 1


@pytest.mark.parametrize("status", ["incomplete", "ready_for_complete"])
def test_a_status_in_which_complete_placed_no_order_is_failed(status):
    from linkhash.provo.rails.ucp import checkout_outcome

    assert checkout_outcome(Business().checkout(status), None, {}).status.value == "failed"


def refusal(code: str) -> dict:
    """A UCP error message, as a business words one: its code, severity and words."""
    return {"type": "error", "code": code, "severity": "recoverable", "content": "declined"}


@pytest.mark.parametrize(
    "c, code",
    [
        (
            {"ucp": {"version": "2026-08-25", "status": "error"}, "messages": [refusal("out_of_stock")]},
            "counterparty_rejected",
        ),
        (Business().checkout("incomplete", messages=[refusal("eligibility_invalid")]), "validation_failed"),
    ],
)
def test_a_refusal_s_message_is_the_business_s_own_code(c, code):
    """The business's message code (out_of_stock) is the failure's message, POV's code beside it. Catches POV's
    code given twice, the business's word lost."""
    from linkhash.provo.rails.ucp import checkout_outcome

    out = checkout_outcome(c, None, {}).to_dict()
    assert (out["error"]["code"], out["error"].get("message")) == (code, c["messages"][0]["code"])


def test_a_refusal_s_own_words_are_logged_by_the_receipt_s_id(business, caplog):
    """Catches the business's words being named "logged" in the receipt and then thrown away: the signed receipt
    keeps its code (payment_failed), the log what it said, by the receipt's id."""
    business.mode = "declined"
    with caplog.at_level(logging.DEBUG, logger="linkhash.provo"):
        r = checkout(business)
    assert r is not None
    detail = r.to_dict()["railDetail"]
    assert (detail["messageCode"], detail["logged"]) == ("payment_failed", ["messageText"])
    assert "messageText" not in detail
    (said,) = [m for m in caplog.messages if m.startswith("rail detail for receipt")]
    assert r.receipt_id in said and '"messageText": "declined"' in said


def test_a_canceled_checkout_resolves_as_failed():
    signer = LocalSigner(SEED)
    b = Business()
    b.mode = "async"
    pending = checkout(b)
    b.state = "canceled"
    assert pending is not None
    r = resolve(
        pending, prev_hash=pending.receipt_hash, signer=signer, http=httpx.Client(transport=httpx.MockTransport(b))
    )
    assert r is not None
    assert r.to_dict()["outcome"]["status"] == "failed"


def test_checks_catch_a_token_bound_to_another_checkout(business):
    signer = LocalSigner(SEED)
    r = present(checkout(business)).to_dict()
    r["railDetail"]["tokenBindingId"] = "chk_other"
    body = {k: v for k, v in r.items() if k not in ("prevReceiptHash", "receiptHash", "signature")}
    report = verify([seal(body, None, signer)], [signer.public_key()], checks=[UCPChecks()])
    assert report.error is not None
    assert not report.ok and "another checkout" in report.error


def test_a_sync_client_works_the_same(business):
    shop = attach(
        LocalSigner(SEED), httpx.Client(base_url=BASE, transport=httpx.MockTransport(business)), policy=NO_POLICY
    )
    c = shop.post("/checkout-sessions", json={}).json()
    with payment(agent_name="a", idempotency_key="sync-1", prev_hash=None) as p:
        shop.post(
            f"/checkout-sessions/{c['id']}/complete",
            json={"payment": instrument()},
            headers={"Idempotency-Key": "mine"},
        )
    assert p.receipt is not None
    assert p.receipt.status == "settled" and business.seen_keys == ["mine"]  # yours is kept


def test_one_payment_per_block(business):
    from linkhash.provo import OnePaymentPerBlock

    shop = attach(
        LocalSigner(SEED), httpx.Client(base_url=BASE, transport=httpx.MockTransport(business)), policy=NO_POLICY
    )
    c = shop.post("/checkout-sessions", json={}).json()
    with payment(agent_name="a", idempotency_key="once", prev_hash=None) as p:
        shop.post(f"/checkout-sessions/{c['id']}/complete", json={"payment": instrument()})
        with pytest.raises(OnePaymentPerBlock):
            shop.post(f"/checkout-sessions/{c['id']}/complete", json={"payment": instrument()})
    assert p.receipt is not None
    assert business.completes == 1 and p.receipt.status == "settled"


def test_a_handler_named_final_settles_irreversible(business):
    shop = attach(
        LocalSigner(SEED),
        httpx.Client(base_url=BASE, transport=httpx.MockTransport(business)),
        policy=NO_POLICY,
        finality={"crypto_pay": "irreversible"},
    )
    c = shop.post("/checkout-sessions", json={}).json()
    with payment(agent_name="a", idempotency_key="crypto-1", prev_hash=None) as p:
        shop.post(f"/checkout-sessions/{c['id']}/complete", json={"payment": instrument("crypto_pay")})
    assert p.receipt is not None
    assert p.receipt.to_dict()["outcome"]["finalityClass"] == "irreversible"
    with pytest.raises(ValueError):
        attach(LocalSigner(SEED), httpx.Client(), policy=NO_POLICY, finality={"x": "forever"})


@pytest.mark.parametrize("over", ["rest", "mcp"])
def test_a_handler_named_final_resolves_irreversible(over):
    """Catches a payment that can't be reversed resolved as one that can."""
    b, finality = Business(), {"stripe_payments": "irreversible"}
    b.mode = "error"
    unknown = present(checkout(b, tokenize=False))
    b.state = "completed"
    given = {"prev_hash": unknown.receipt_hash, "signer": LocalSigner(SEED)}

    def resolved(**kw):
        if over == "rest":
            r = resolve(unknown, http=httpx.Client(transport=httpx.MockTransport(b)), **given, **kw)
        else:
            r = asyncio.run(aresolve_mcp(unknown, session=McpSession(b), ucp_agent={}, **given, **kw))
        return present(r).to_dict()["outcome"]["finalityClass"]

    assert (resolved(finality=finality), resolved()) == ("irreversible", "reversible_window")


def test_the_selected_instrument_is_the_one_that_paid(business):
    """UCP lets a complete carry several instruments and marks the one that pays. Catches the first one taken for it:
    the receipt then names another handler, and that one's finality."""
    shop = attach(
        LocalSigner(SEED),
        httpx.Client(base_url=BASE, transport=httpx.MockTransport(business)),
        policy=NO_POLICY,
        finality={"crypto_pay": "irreversible"},
    )
    (card,), (crypto,) = instrument()["instruments"], instrument("crypto_pay")["instruments"]
    both = {"instruments": [{**card, "selected": False}, {**crypto, "id": "instr_2", "type": "crypto"}]}
    c = shop.post("/checkout-sessions", json={}).json()
    with payment(agent_name="a", idempotency_key="two", prev_hash=None) as p:
        shop.post(f"/checkout-sessions/{c['id']}/complete", json={"payment": both})
    r = present(p.receipt).to_dict()
    assert (r["railDetail"]["handlerId"], r["railDetail"]["instrumentType"]) == ("crypto_pay", "crypto")
    assert r["outcome"]["finalityClass"] == "irreversible"


# ---- over MCP: the same business, as UCP's MCP binding's tools ---------------------------------


class McpError(Exception):
    """As the MCP SDK raises a JSON-RPC error (its own class is MCPError, with .code)."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class ToolResult:
    def __init__(self, body, is_error=False):
        self.structured_content, self.is_error = body, is_error


class McpSession:
    """An MCP client session to the business: each UCP tool is the REST call it maps to."""

    TOOLS = {
        "create_checkout": ("POST", "/checkout-sessions"),
        "get_checkout": ("GET", "/checkout-sessions/{id}"),
        "complete_checkout": ("POST", "/checkout-sessions/{id}/complete"),
        "cancel_checkout": ("POST", "/checkout-sessions/{id}/cancel"),
    }

    def __init__(self, business):
        self.business, self.calls = business, []

    async def call_tool(self, name, arguments=None, read_timeout_seconds=None):
        arguments = arguments or {}
        self.calls.append((name, arguments))
        method, path = self.TOOLS[name]
        headers = {"Idempotency-Key": (arguments.get("meta") or {}).get("idempotency-key") or ""}
        url = BASE + path.format(id=arguments.get("id"))
        request = httpx.Request(method, url, headers=headers, json=arguments.get("checkout") or {})
        try:
            response = self.business(request)
        except httpx.ReadTimeout as e:
            raise McpError(-32001, "request timed out") from e
        if response.status_code >= 400:
            raise McpError(-32000, response.json().get("content", "protocol error"))
        return ToolResult(response.json())


def test_mcp_a_complete_with_no_block_open_isn_t_sent(business):
    """As over REST, it is refused. Catches a payment made over MCP that leaves no receipt."""
    from linkhash.provo import NoPaymentBlock

    session = attach_mcp(LocalSigner(SEED), McpSession(business), policy=NO_POLICY)
    with pytest.raises(NoPaymentBlock):
        asyncio.run(session.call_tool("complete_checkout", {"meta": {}, "id": "chk_1", "checkout": {}}))
    assert business.completes == 0


def test_mcp_your_own_idempotency_key_is_kept(business):
    """Catches your key replaced by the block's: a retry under your key would then be another payment."""
    session = attach_mcp(LocalSigner(SEED), McpSession(business), policy=NO_POLICY)

    async def go():
        c = (await session.call_tool("create_checkout", {"meta": {}, "checkout": {}})).structured_content
        with payment(agent_name="a", idempotency_key="the-block-s", prev_hash=None) as p:
            complete = {"meta": {"idempotency-key": "mine"}, "id": c["id"], "checkout": {"payment": instrument()}}
            await session.call_tool("complete_checkout", complete)
        return p.receipt

    r = present(asyncio.run(go())).to_dict()
    assert business.seen_keys == ["mine"] and r["railDetail"]["idempotencyKey"] == "mine"


def mcp_checkout(b, *, key="m1", prev=None, finality=None):
    session = attach_mcp(LocalSigner(SEED), McpSession(b), policy=NO_POLICY, finality=finality)
    meta = {"ucp-agent": {"profile": "https://agent.example/.well-known/ucp"}}

    async def go():
        c = (
            await session.call_tool("create_checkout", {"meta": meta, "checkout": {"line_items": []}})
        ).structured_content
        # inner: the error is the receipt's to report, so the block ends normally
        with payment(agent_name="trip-agent", idempotency_key=key, prev_hash=prev) as p, contextlib.suppress(McpError):
            await session.call_tool(
                "complete_checkout", {"meta": meta, "id": c["id"], "checkout": {"payment": instrument()}}
            )
        return p.receipt, session

    return asyncio.run(go())


def test_mcp_each_ending_and_one_chain():
    signer = LocalSigner(SEED)
    chain, prev = [], None
    for mode in ["ok", "async", "declined", "error", "bad", "lost"]:
        b = Business()
        b.mode = mode
        r, session = mcp_checkout(b, key=f"m-{mode}", prev=prev)
        assert r is not None
        chain.append(r.to_dict())
        prev = r.receipt_hash
        if mode == "ok":  # Provo set the idempotency key UCP's MCP binding requires, in meta
            assert b.seen_keys == ["m-ok"] and session.calls[-1][1]["meta"]["idempotency-key"] == "m-ok"
    got = [(r["outcome"]["status"], (r["outcome"].get("error") or {}).get("code")) for r in chain]
    assert got == [
        ("settled", None),
        ("pending", None),
        ("failed", "counterparty_rejected"),  # payment_failed, as a business outcome
        ("settlement_unknown", "rail_unavailable"),  # -32000 after complete: closed, or refused? can't tell
        ("settlement_unknown", "rail_unavailable"),
        ("settlement_unknown", "timeout"),  # MCP's request timeout (-32001)
    ]
    assert all(r["railDetail"]["transport"] == "mcp" for r in chain)
    assert chain[3]["railDetail"]["mcpErrorCode"] == -32000 and "httpStatus" not in chain[0]["railDetail"]
    assert chain[0]["intent"]["to"] == {"sessionId": "chk_1"} and chain[0]["railReference"] == "ord_1"
    report = verify(chain, [signer.public_key()], checks=[UCPChecks()])
    assert report.ok, report.error


def test_mcp_resolve_asks_get_checkout():
    signer = LocalSigner(SEED)
    b = Business()
    b.mode = "error"
    unknown, session = mcp_checkout(b)
    assert unknown is not None
    assert unknown.status == "settlement_unknown"
    b.state = "completed"
    agent = {"profile": "https://agent.example/.well-known/ucp"}
    done = asyncio.run(
        aresolve_mcp(unknown, prev_hash=unknown.receipt_hash, signer=signer, session=McpSession(b), ucp_agent=agent)
    )
    assert done is not None
    assert done.status == "settled" and b.completes == 1  # never paid again


def test_mcp_a_refused_request_never_ran():
    class Refusing(McpSession):
        async def call_tool(self, name, arguments=None, read_timeout_seconds=None):
            if name == "complete_checkout":
                raise McpError(-32602, "invalid params: no payment")
            return await super().call_tool(name, arguments, read_timeout_seconds)

    b = Business()
    session = attach_mcp(LocalSigner(SEED), Refusing(b), policy=NO_POLICY)

    async def go():
        c = (await session.call_tool("create_checkout", {"meta": {}, "checkout": {}})).structured_content
        with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p, pytest.raises(McpError):
            await session.call_tool("complete_checkout", {"meta": {}, "id": c["id"], "checkout": {}})
        return p.receipt

    r = present(asyncio.run(go())).to_dict()
    assert r["outcome"]["status"] == "failed" and b.completes == 0


def test_a_signed_request_is_recorded(business):
    shop = attach(
        LocalSigner(SEED), httpx.Client(base_url=BASE, transport=httpx.MockTransport(business)), policy=NO_POLICY
    )
    c = shop.post("/checkout-sessions", json={}).json()
    signed = {
        "Signature-Input": 'sig1=("@method" "@path" "ucp-agent" "idempotency-key" "content-digest");'
        'keyid="agent-key-1";created=1738617600;tag="web-bot-auth"',
        "Signature": "sig1=:c2lnbmF0dXJl:",
    }
    with payment(agent_name="a", idempotency_key="s1", prev_hash=None) as p:
        shop.post(f"/checkout-sessions/{c['id']}/complete", json={"payment": instrument()}, headers=signed)
    assert p.receipt is not None
    d = p.receipt.to_dict()["railDetail"]
    assert (d["signatureKeyId"], d["signatureTag"]) == ("agent-key-1", "web-bot-auth")


def test_jcs_writes_numbers_as_ecmascript_does():
    from linkhash.core import canonicalize

    cases = {1e21: "1e+21", 1e20: "100000000000000000000", 1e-7: "1e-7", 0.000001: "0.000001", 4.5: "4.5"}
    cases.update({-0.0: "0", 123.456: "123.456", 1.5e-10: "1.5e-10", 2.0: "2", 333333333.33333329: "333333333.3333333"})
    for value, written in cases.items():
        assert canonicalize(value, allow_floats=True).decode() == written, value
    assert (
        canonicalize({"b": [1, 2.5, None], "a": "é", "€": True}, allow_floats=True).decode()
        == '{"a":"é","b":[1,2.5,null],"€":true}'
    )


def _eip3009(payer, payee, nonce):
    authorization = {"from": payer, "to": payee, "value": "899000", "nonce": nonce, "validBefore": "1999999999"}
    return {"authorization": authorization}


def _permit2(payer, payee, nonce):
    permitted = {"token": "0x036CbD53842c5426634e7929541eC2318f3dCF7e", "amount": "899000"}
    witness = {"to": payee, "validAfter": "0"}
    spender = "0x" + "dd" * 20  # x402's proxy, which isn't whom it pays
    signed = {"permitted": permitted, "from": payer, "spender": spender, "nonce": nonce, "deadline": "1999999999"}
    return {"permit2Authorization": {**signed, "witness": witness}}


@pytest.mark.parametrize(("signs", "method"), [(_eip3009, "eip3009"), (_permit2, "permit2")])
def test_a_crypto_credential_says_who_paid_and_what_it_authorized(business, signs, method):
    """A crypto handler's credential is a signed x402 payment, by EIP-3009 or Permit2: the receipt keeps who signed it
    and what it authorized (never the signature), so the transfer can be found on-chain."""
    import base64

    signed = {
        "x402Version": 2,
        "accepted": {"network": "eip155:84532", "asset": "0x036CbD53842c5426634e7929541eC2318f3dCF7e"},
        "payload": {
            "signature": "0xsignature_secret",
            **signs("0x" + "aa" * 20, "0x" + "bb" * 20, "0x" + "cc" * 32),
        },
    }
    token = base64.b64encode(json.dumps(signed).encode()).decode()
    shop = attach(
        LocalSigner(SEED),
        httpx.Client(base_url=BASE, headers=UCP_AGENT, transport=httpx.MockTransport(business)),
        policy=NO_POLICY,
    )
    c = shop.post("/checkout-sessions", json={"line_items": [{"item": {"id": "pass"}, "quantity": 1}]}).json()
    body = {
        "instruments": [
            {
                "id": "i1",
                "handler_id": "crypto",
                "type": "crypto",
                "selected": True,
                "credential": {"type": "x402_payment", "token": token},
            }
        ]
    }
    with payment(agent_name="trip-agent", idempotency_key="k-crypto", prev_hash=None) as p:
        shop.post(f"/checkout-sessions/{c['id']}/complete", json={"payment": body})
    assert p.receipt is not None
    d = p.receipt.to_dict()["railDetail"]
    assert (d["x402Payer"], d["x402PayTo"], d["x402AmountAtomic"]) == ("0x" + "aa" * 20, "0x" + "bb" * 20, "899000")
    assert (d["x402Network"], d["x402Nonce"], d["x402ValidBefore"]) == ("eip155:84532", "0x" + "cc" * 32, 1999999999)
    assert d["x402TransferMethod"] == method
    assert "signature_secret" not in json.dumps(p.receipt.to_dict())


def test_a_failed_payment_over_the_tokens_limit_is_the_agents_own_limit():
    """UCP's payment_failed doesn't say why: a total over the payment token's usage limit, set by the agent,
    is limit_exceeded, from the receipt's own amounts."""
    from linkhash.provo.rails.ucp import checkout_outcome

    failed = Business(60000).checkout("incomplete", messages=[refusal("payment_failed")])
    over = checkout_outcome(failed, None, {"tokenMaxMinor": 10000, "tokenCurrency": "usd"})
    assert over.error is not None
    assert over.error.message is not None
    assert over.error.code.value == "limit_exceeded" and "token's limit (10000)" in over.error.message
    assert (
        present(checkout_outcome(failed, None, {"tokenMaxMinor": 90000, "tokenCurrency": "usd"}).error).code.value
        == "counterparty_rejected"
    )


def test_the_receipt_names_the_checkouts_transport_not_the_tokenizers():
    """A handler's tokenizer is often REST while the checkout runs over MCP: when a policy refuses the token,
    the tokenizer's client writes the receipt, and it names the transport the checkout used."""
    from linkhash.provo import PolicyBlocked, policy

    b = Business()  # 899 USD
    limits = policy(policy_id="t", max_per_tx={"USD": "500"})  # one policy, given to both clients of the checkout
    session = attach_mcp(LocalSigner(SEED), McpSession(b), policy=limits)
    tokenizer = attach(
        LocalSigner(SEED), httpx.AsyncClient(headers=UCP_AGENT, transport=httpx.MockTransport(b)), policy=limits
    )

    async def go():
        with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
            c = (await session.call_tool("create_checkout", {"meta": {}, "checkout": {}})).structured_content
            with pytest.raises(PolicyBlocked):  # over the policy: no token
                await tokenizer.post(
                    "https://tokenizer.example/ucp/tokenize",
                    json={
                        "binding": {"type": "dev.ucp.shopping.checkout", "id": c["id"]},
                        "usage_limits": {"max_amount": 89900, "currency": "usd"},
                    },
                )
        assert p.receipt is not None
        return p.receipt.to_dict()

    r = asyncio.run(go())
    assert r["outcome"]["status"] == "policy_blocked" and r["railDetail"]["transport"] == "mcp"


def test_clients_of_one_checkout_attached_with_different_policies_all_decide_it(business, caplog):
    """A checkout's shop client and its tokenizer's, attached with different policies: each one's policies decide the
    payment, and a warning says they differ. The tokenizer's allows the token; the shop's then refuses the complete,
    though the payment was already allowed once. Catches the policy of the client that asks second being skipped."""
    from linkhash.provo import PolicyBlocked, policy

    def clients(shop_cap: str):
        made = [
            httpx.AsyncClient(base_url=BASE, headers=UCP_AGENT, transport=httpx.MockTransport(business)) for _ in "12"
        ]
        shop = attach(LocalSigner(SEED), made[0], policy=policy(policy_id="shop", max_per_tx={"USD": shop_cap}))
        tokenizer = attach(LocalSigner(SEED), made[1], policy=policy(policy_id="tokens", max_per_tx={"USD": "5000"}))
        return shop, tokenizer

    async def go(shop, tokenizer, key):
        c = (
            await shop.post("/checkout-sessions", json={"line_items": [{"item": {"id": "pass"}, "quantity": 1}]})
        ).json()
        with payment(agent_name="trip-agent", idempotency_key=key, prev_hash=None) as p:
            await tokenizer.post(
                "https://tokenizer.example/ucp/tokenize",
                json={
                    "credential": {"type": "pan", "number": "4242424242424242"},
                    "binding": {"type": "dev.ucp.shopping.checkout", "id": c["id"]},
                    "usage_limits": {"max_amount": 89900, "currency": "usd"},
                },
            )
            await shop.post(f"/checkout-sessions/{c['id']}/complete", json={"payment": instrument()})
        return p

    # 899 USD: within the tokenizer's 5000, over the shop's 500
    with caplog.at_level(logging.WARNING, logger="linkhash.provo"), pytest.raises(PolicyBlocked) as refused:
        asyncio.run(go(*clients("500"), "k-refused"))
    r = present(present(refused.value.payment).receipt).to_dict()
    decided = [(d["policyId"], d["kind"]) for d in r["verdict"]["decisions"] if d["policyId"]]
    assert r["outcome"]["status"] == "policy_blocked" and decided == [("tokens", "allow"), ("shop", "deny")]
    assert "clients attached with different policies" in caplog.text and "tokens, shop" in caplog.text
    paid_under_both = present(asyncio.run(go(*clients("1000"), "k-paid")).receipt).to_dict()
    both = [(d["policyId"], d["kind"]) for d in paid_under_both["verdict"]["decisions"] if d["policyId"]]
    assert paid_under_both["outcome"]["status"] == "settled" and both == [("tokens", "allow"), ("shop", "allow")]


def test_a_complete_refused_before_it_s_sent_says_what_would_have_paid(business):
    """A complete a policy refuses never goes out, and its receipt still says which instrument would have paid: the
    selected one's handler and types (never its credential). With no token asked for first (a crypto handler's
    credential is the payment itself), complete is the only call that shows it."""
    from linkhash.provo import PolicyBlocked, policy

    shop = attach(
        LocalSigner(SEED),
        httpx.AsyncClient(base_url=BASE, headers=UCP_AGENT, transport=httpx.MockTransport(business)),
        policy=policy(policy_id="t", max_per_tx={"USD": "500"}),
    )

    async def go():
        c = (
            await shop.post("/checkout-sessions", json={"line_items": [{"item": {"id": "pass"}, "quantity": 1}]})
        ).json()
        with (
            payment(agent_name="a", idempotency_key="k", prev_hash=None) as p,
            pytest.raises(PolicyBlocked),
        ):  # 899 USD, over the policy's 500
            await shop.post(f"/checkout-sessions/{c['id']}/complete", json={"payment": instrument("x402")})
        assert p.receipt is not None
        return p.receipt.to_dict()

    r = asyncio.run(go())
    assert r["outcome"]["status"] == "policy_blocked" and business.completes == 0  # never sent
    d = r["railDetail"]
    assert (d["handlerId"], d["instrumentType"], d["credentialType"]) == ("x402", "card", "stripe_payment_token")
    assert (d["instrumentBrand"], d["instrumentLast4"]) == ("visa", "4242")
    assert "spt_secret" not in json.dumps(r)


def test_your_own_block_gets_its_reply_from_the_rail(business):
    """In your own payment() block, UCP over REST fills in p.response from complete's reply it saw: nothing to set.
    Catches p.response left empty (no reply) unless you set it."""
    p = paid(business)
    assert p.response.status_code == 200 and p.response.json()["status"] == "completed"
