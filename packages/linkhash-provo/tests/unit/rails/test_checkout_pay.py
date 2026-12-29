"""Checkouts through provo.pay / quote / apay: UCP over REST (sync and async) and MCP, and ACP, each the protocol's
own steps (create or get, the user's mandates under UCP's AP2 extension, the credential, complete), with your
credential step or the protocols' own (ucp.tokenize, acp.delegate_payment). Offline, against in-memory businesses."""

import asyncio
import json
import threading
import time
from datetime import datetime

import pytest

pytest.importorskip("mcp", reason="install with: uv run --group rails ...")

import httpx
from mcp import Client
from support.acp_merchant import BASE as ACP
from support.acp_merchant import Merchant
from support.sdks import CHECKOUT_RAILS
from support.ucp_business import BASE as UCP
from support.ucp_business import Business, business_server, instrument

from linkhash import provo
from linkhash.provo import NO_POLICY, LocalSigner, PolicyBlocked, QuoteStatus, policy, verify
from linkhash.provo.rails import acp, ucp

SIGNER = LocalSigner(bytes(range(32)))
PROFILE = "https://agent.example/.well-known/ucp"
CARD = {"type": "card", "display_brand": "visa", "display_last4": "4242"}


def ucp_client(business, *, sync=True, seen=None, policy=NO_POLICY):
    def route(request):
        if seen is not None:
            seen.append((request.method, request.url.path, dict(request.headers), request.content))
        return business(request)

    kind = httpx.Client if sync else httpx.AsyncClient
    return ucp.attach(
        SIGNER,
        kind(transport=httpx.MockTransport(route), headers={"UCP-Agent": f'profile="{PROFILE}"'}),
        policy=policy,
    )


def cart():
    return {"line_items": [{"item": {"id": "fares"}, "quantity": 1}], "payment": instrument()}


def block(key):
    return {"agent_name": "trip-agent", "idempotency_key": key, "prev_hash": None}


def test_a_ucp_checkout_in_one_call(tmp_path):
    b, seen = Business(), []
    shop = ucp_client(b, seen=seen)
    p = provo.pay(
        UCP,
        rails=[shop],
        options=provo.ucp(cart=cart(), credential=ucp.tokenize(shop, f"{UCP}/tokenize")),
        **block("k1"),
    )
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert p.rail == "ucp" and r["outcome"]["status"] == "settled" and r["railReference"] == "ord_1"
    assert p.checkout is not None
    assert p.checkout["status"] == "completed" and b.completes == 1 and b.seen_keys == ["k1"]  # the block's key
    assert r["intent"]["maxMoney"] == {"amount": "899", "currency": "USD"}  # the token's limit: the total
    paid = b.seen_payments[0]["instruments"][0]
    assert paid["handler_id"] == "stripe_payments" and paid["credential"] == {
        "type": "stripe_payment_token",
        "token": "spt_secret",
    }
    tokenized = json.loads(next(c for m, path, _, c in seen if path.endswith("/tokenize")))
    assert tokenized == {
        "binding": {"type": "dev.ucp.shopping.checkout", "id": "chk_1"},
        "usage_limits": {"max_amount": 89900, "currency": "USD"},
    }
    assert [path.rsplit("/", 1)[-1] for m, path, _, _ in seen] == ["checkout-sessions", "tokenize", "complete"]
    assert verify([r], [SIGNER.public_key()]).ok


def test_the_quote_opens_the_checkout_and_pay_completes_that_one():
    b, seen = Business(), []
    shop = ucp_client(b, seen=seen)
    q = provo.quote(UCP, rails=[shop], options=provo.ucp(cart=cart()))
    assert q.offer is not None
    assert q.status is QuoteStatus.OFFERED and q.checkout == "chk_1" and q.offer["offerRef"] == "chk_1"
    assert q.to_dict()["checkout"] == "chk_1"
    with pytest.raises(ValueError, match="the instrument you pay with"):  # this business doesn't echo it back
        provo.pay(
            UCP,
            rails=[shop],
            options=provo.ucp(checkout=q, credential=lambda c: {"type": "x", "token": "t"}),
            **block("k0"),
        )
    pay_with = lambda c: {"type": "x", "token": "t"}  # noqa: E731
    p = provo.pay(
        UCP, rails=[shop], options=provo.ucp(cart=cart(), checkout=q, credential=pay_with), **block("k1")
    )  # cart: only read
    assert p.receipt is not None
    assert p.receipt.status == "settled" and p.receipt.to_dict()["offer"]["offerRef"] == "chk_1"
    # opened once (by the quote); read again inside the block, then completed: never a second checkout
    assert [(m, path.rsplit("/", 1)[-1]) for m, path, _, _ in seen] == [
        ("POST", "checkout-sessions"),
        ("GET", "chk_1"),
        ("GET", "chk_1"),
        ("GET", "chk_1"),
        ("POST", "complete"),
    ]


def test_ucp_checkouts_async_and_over_mcp():
    b = Business()

    async def go():
        shop = ucp_client(b, sync=False)
        rest = await provo.apay(
            UCP,
            rails=[shop],
            options=provo.ucp(cart=cart(), credential=ucp.tokenize(shop, f"{UCP}/tokenize")),
            **block("a1"),
        )
        async with Client(business_server(b)) as client:
            session = ucp.attach_mcp(SIGNER, client, policy=NO_POLICY)

            async def credential(checkout):  # a step of your own, async
                return {"type": "stripe_payment_token", "token": f"tok-for-{checkout['id']}"}

            over_mcp = await provo.apay(
                "mcp://travel-shop",
                rails=[session],
                options=provo.ucp(cart=cart(), credential=credential, profile=PROFILE),
                **block("m1"),
            )
        return rest, over_mcp

    rest, over_mcp = asyncio.run(go())
    assert rest.receipt is not None
    assert over_mcp.receipt is not None
    assert rest.receipt.status == "settled" and over_mcp.receipt.status == "settled"
    assert over_mcp.receipt.to_dict()["railDetail"]["transport"] == "mcp"
    assert b.seen_payments[-1]["instruments"][0]["credential"]["token"] == "tok-for-chk_1"
    assert b.seen_keys[-1] == "m1"  # the block's key, in the MCP call's meta


def test_a_quote_over_mcp_opens_the_checkout_and_apay_completes_that_one():
    """Over UCP's MCP binding, as over REST: aquote(cart=...) opens the checkout (create_checkout, outside any block)
    and reads it (get_checkout), its total the offer, decided by a policy without holding anything; apay(checkout=q)
    reads that checkout again and completes it, never opening a second."""
    b = Business()
    budget = policy(policy_id="trip", budget={"USD": "1000"}, receipts=[])

    async def go():
        async with Client(business_server(b)) as client:
            session = ucp.attach_mcp(SIGNER, client, policy=budget, business="https://shop.example/ucp/mcp")
            q = await provo.aquote("https://shop.example/ucp/mcp", rails=[session], options=provo.ucp(cart=cart()))
            pay_with = lambda c: {"type": "stripe_payment_token", "token": "tok"}  # noqa: E731
            p = await provo.apay(
                "https://shop.example/ucp/mcp",
                rails=[session],
                options=provo.ucp(cart=cart(), checkout=q, credential=pay_with),
                **block("m1"),
            )
            return q, p

    q, p = asyncio.run(go())
    assert q.offer is not None
    assert q.status is QuoteStatus.OFFERED and q.checkout == "chk_1" and q.offer["offerRef"] == "chk_1"
    assert q.verdict is not None
    assert q.offer["amount"] == {"amount": "899", "currency": "USD"} and q.verdict["kind"] == "allow"
    assert p.receipt is not None
    assert budget.spent == {"USD": "899"} and p.receipt.status == "settled"  # the quote held nothing; the payment did
    assert p.receipt.to_dict()["offer"]["offerRef"] == "chk_1" and b.completes == 1  # the quote's checkout, paid


def test_over_mcp_the_business_you_attached_for_is_whom_the_checkout_pays():
    """Over MCP a checkout has no URL of its own: attach_mcp(business=...) names the business the session is connected
    to, so the receipt names it (intent.to.url, railDetail.business) from the start, and a policy's merchant_allowlist
    decides it, before complete is sent (a credential step of your own isn't Provo's to watch, so it runs first).
    Without it, the receipt names only the session, and an allowlist refuses (it has nothing to match)."""
    b, asked = Business(), []

    async def credential(checkout):
        asked.append(checkout["id"])
        return {"type": "stripe_payment_token", "token": "tok"}

    def pay(key, allow, business):
        async def go():
            async with Client(business_server(b)) as client:
                shops = policy(policy_id="shops", merchant_allowlist=allow)
                session = ucp.attach_mcp(SIGNER, client, policy=shops, business=business)
                try:  # inside the session: its task group would wrap the refusal
                    return await provo.apay(
                        "mcp://travel-shop",
                        rails=[session],
                        options=provo.ucp(cart=cart(), credential=credential),
                        **block(key),
                    )
                except PolicyBlocked as e:
                    return e.payment

        return asyncio.run(go())

    paid = pay("m1", ["shop.example"], "https://shop.example/ucp/mcp")
    assert paid is not None
    assert paid.receipt is not None
    r = paid.receipt.to_dict()
    assert r["outcome"]["status"] == "settled" and r["intent"]["to"] == {
        "url": "https://shop.example",
        "sessionId": "chk_1",
    }
    assert r["railDetail"]["business"] == "https://shop.example" and asked == ["chk_1"]
    other = pay("m2", ["shop.example"], "https://elsewhere.example")
    unnamed = pay("m3", ["shop.example"], None)
    assert other is not None
    assert unnamed is not None
    assert other.receipt is not None
    assert unnamed.receipt is not None
    assert [other.receipt.status, unnamed.receipt.status] == ["policy_blocked", "policy_blocked"]
    assert b.completes == 1  # neither was completed
    with pytest.raises(ValueError, match="business"):
        ucp.attach_mcp(SIGNER, McpLike(), policy=NO_POLICY, business="shop.example")


class McpLike:
    async def call_tool(self, name, arguments=None):
        return None


def test_an_acp_checkout_with_the_payment_provider_s_delegated_token():
    """Catches an allowance wider than the checkout: for more, longer, in another currency, or for another session or
    merchant."""
    m, seen = Merchant(), []
    m.currency = "eur"

    def route(request):
        seen.append((request.url.path, request.content))
        return m(request)

    shop = acp.attach(SIGNER, httpx.Client(transport=httpx.MockTransport(route)), policy=NO_POLICY)
    step = acp.delegate_payment(
        shop,
        "https://psp.example/agentic_commerce/delegate_payment",
        payment_method=CARD,
        merchant_id="fare-shop",
        limit=50000,  # never more than 500.00, whatever the total
        payment_data={"handler_id": "stripe"},
        expires_in=600,
    )
    before = int(time.time())
    p = provo.pay(
        ACP,
        rails=[shop],
        options=provo.acp(cart={"line_items": [{"id": "fares", "quantity": 1}]}, credential=step),
        **block("c1"),
    )
    after = time.time()
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert p.rail == "acp" and r["outcome"]["status"] == "settled" and m.completes == 1
    assert r["intent"]["maxMoney"] == {"amount": "500", "currency": "EUR"}  # the allowance, capped
    delegated = json.loads(next(c for path, c in seen if path.endswith("/delegate_payment")))
    assert delegated["payment_method"] == CARD
    expires = delegated["allowance"].pop("expires_at")
    assert before + 600 <= datetime.fromisoformat(expires).timestamp() <= after + 600
    assert delegated["allowance"] == {
        "reason": "one_time",
        "max_amount": 50000,
        "currency": "eur",  # the session's
        "checkout_session_id": "cs_1",
        "merchant_id": "fare-shop",
    }
    completed = json.loads(next(c for path, c in seen if path.endswith("/complete")))
    assert completed["payment_data"] == {
        "handler_id": "stripe",
        "instrument": {"type": "card", "credential": {"type": "spt", "token": "vt_secret_token"}},
    }


def test_a_policy_decides_a_checkout_before_its_token_is_asked_for():
    b = Business()  # 899.00 USD
    shop = ucp_client(b, policy=policy(policy_id="trip", max_per_tx={"USD": "500"}))
    with pytest.raises(PolicyBlocked, match="policy trip: per_tx_cap") as refused:
        provo.pay(
            UCP,
            rails=[shop],
            options=provo.ucp(cart=cart(), credential=ucp.tokenize(shop, f"{UCP}/tokenize")),
            **block("k"),
        )
    assert refused.value.payment is not None
    assert refused.value.payment.receipt is not None
    assert refused.value.payment.receipt.status == "policy_blocked" and b.completes == 0


def _acp_shop(m, policy=NO_POLICY):
    return acp.attach(SIGNER, httpx.Client(transport=httpx.MockTransport(m)), policy=policy)


def _acp_step(shop):
    return acp.delegate_payment(
        shop,
        "https://psp.example/agentic_commerce/delegate_payment",
        payment_method=CARD,
        merchant_id="fare-shop",
        limit=200000,
        payment_data={"handler_id": "stripe"},
    )


@pytest.mark.parametrize("rail", ["ucp", "acp"])
def test_a_price_above_the_quoted_price_is_price_exceeded_not_a_policy_s_refusal(rail):
    """pay(q): the quoted price is the payment's own ceiling. The checkout's total rose after the quote: failed ·
    price_exceeded · authorize (raise_ceiling_or_abort), PriceExceeded raised, nothing completed, and no policy's
    decision on the receipt, which verifies. Catches it recorded as policy_blocked, as a policy of the library's."""
    if rail == "ucp":
        merchant = Business()
        shop = ucp_client(merchant)
        options = provo.ucp(cart=cart(), credential=ucp.tokenize(shop, f"{UCP}/tokenize"))
        q = provo.quote(UCP, rails=[shop], options=options)
    else:
        merchant = Merchant()
        shop = _acp_shop(merchant)
        options = provo.acp(cart={"line_items": [{"id": "fares", "quantity": 1}]}, credential=_acp_step(shop))
        q = provo.quote(ACP, rails=[shop], options=options)
    assert q.status is QuoteStatus.OFFERED and q.offer is not None
    merchant.total = 99900  # 999.00, after a quote of 899.00
    with pytest.raises(provo.PriceExceeded, match="above this payment's ceiling, 899 USD") as stopped:
        provo.pay(q, rails=[shop], **block("k"))
    p = stopped.value.payment
    assert p is not None and p.receipt is not None
    r = p.receipt.to_dict()
    o = r["outcome"]
    assert (o["status"], o["stage"], o["error"]["code"], o["error"]["retryAction"], o["error"]["retryable"]) == (
        "failed",
        "authorize",
        "price_exceeded",
        "raise_ceiling_or_abort",
        False,
    )
    assert r["verdict"] is None and merchant.completes == 0
    assert verify([r], [SIGNER.public_key()]).ok


@pytest.mark.parametrize("rail", CHECKOUT_RAILS)
def test_a_price_quoted_in_one_currency_isn_t_paid_in_another(rail):
    """Quoted 899 USD, then asked 899 EUR: the number is the same, and the price isn't. Catches the quoted ceiling
    compared by its number alone."""
    if rail == "ucp":
        merchant, at = Business(), UCP
        shop = ucp_client(merchant)
        options = provo.ucp(cart=cart(), credential=ucp.tokenize(shop, f"{UCP}/tokenize"))
    else:
        merchant, at = Merchant(), ACP
        shop = _acp_shop(merchant)
        options = provo.acp(cart={"line_items": [{"id": "fares", "quantity": 1}]}, credential=_acp_step(shop))
    q = provo.quote(at, rails=[shop], options=options)
    merchant.currency = "EUR"
    with pytest.raises(provo.PriceExceeded, match="the price is in EUR, and this payment's ceiling in USD") as stopped:
        provo.pay(q, rails=[shop], **block("k"))
    assert stopped.value.payment is not None and stopped.value.payment.receipt is not None
    o = stopped.value.payment.receipt.to_dict()["outcome"]
    assert (o["status"], o["error"]["code"]) == ("failed", "price_exceeded") and merchant.completes == 0


def test_a_price_within_the_quoted_price_that_a_policy_refuses_stays_policy_blocked():
    """Within the payment's own ceiling, the policy still decides: a per-payment cap below the price is the
    policy's refusal, policy_blocked. Catches the ceiling taking over the policies' refusals."""
    b = Business()  # 899.00 USD
    shop = ucp_client(b, policy=policy(policy_id="trip", max_per_tx={"USD": "500"}))
    q = provo.quote(
        UCP, rails=[ucp_client(b)], options=provo.ucp(cart=cart(), credential=ucp.tokenize(shop, f"{UCP}/tokenize"))
    )
    with pytest.raises(PolicyBlocked, match="policy trip: per_tx_cap") as refused:
        provo.pay(q, rails=[shop], **block("k"))
    assert not isinstance(refused.value, provo.PriceExceeded)
    assert refused.value.payment is not None and refused.value.payment.receipt is not None
    assert refused.value.payment.receipt.status == "policy_blocked" and b.completes == 0


def test_a_checkout_the_business_never_opened_is_an_option_it_doesn_t_take():
    """A business that opens no checkout (an error answer, here out of stock) takes no payment there: the option is
    passed over, with no receipt, and with none left pay() raises NoRailOffered with the business's own words, so it
    never returns p.ok True with nothing paid. Catches a call that ends 'ok' with nothing bought."""
    asked = []

    def route(request):
        asked.append(request.url.path)
        body = {"ucp": {"version": "2026-08-25", "status": "error"}, "messages": [{"content": "out of stock"}]}
        return httpx.Response(200, json=body)

    shop = ucp.attach(SIGNER, httpx.Client(transport=httpx.MockTransport(route)), policy=NO_POLICY)
    with pytest.raises(provo.NoRailOffered, match=r"takes none of your options \(ucp: .*out of stock") as e:
        provo.pay(UCP, rails=[shop], options=provo.ucp(cart=cart(), credential=lambda c: {}), **block("k"))
    assert e.value.tried == ["ucp"] and asked == ["/ucp/checkout-sessions"]  # opened only: nothing completed
    q = provo.quote(UCP, rails=[shop], options=provo.ucp(cart=cart()))
    assert q.status is QuoteStatus.UNAVAILABLE and q.checkout is None


def test_a_payment_that_ended_with_no_receipt_raises_what_ended_it():
    """The checkout's client was closed, so nothing was sent and nothing recorded: raise_for_status() raises the error
    that ended the payment, as it is."""
    http = httpx.Client(transport=httpx.MockTransport(Business()))
    http.close()
    p = provo.pay(
        UCP,
        rails=[ucp.attach(SIGNER, http, policy=NO_POLICY)],
        options=provo.ucp(cart=cart(), credential=lambda c: {}),
        **block("k"),
    )
    assert p.receipt is None and not p.ok
    with pytest.raises(RuntimeError, match="client has been closed") as e:
        p.raise_for_status()
    assert e.value is p.error


def test_what_a_checkout_refuses_before_anything_is_sent():
    b = Business()
    shop = ucp_client(b)
    tokenize = ucp.tokenize(shop, f"{UCP}/tokenize")
    with pytest.raises(TypeError, match="checkout: the checkout's id"):
        provo.pay(UCP, rails=[shop], options=provo.ucp(checkout=42, credential=tokenize), **block("k"))  # pyright: ignore[reportArgumentType]
    with pytest.raises(TypeError, match="credential"):
        provo.pay(UCP, rails=[shop], options=provo.ucp(cart=cart()), **block("k"))
    with pytest.raises(ValueError, match="needs a ucp client"):  # provo.ucp fixes the rail
        provo.pay(UCP, rails=[], options=provo.ucp(cart=cart(), credential=tokenize), **block("k"))
    with pytest.raises(TypeError, match="sync: use provo.pay"):
        asyncio.run(provo.apay(UCP, rails=[shop], options=provo.ucp(cart=cart(), credential=tokenize), **block("k")))
    with pytest.raises(TypeError, match="sync: use provo.pay"):
        asyncio.run(provo.aquote(UCP, rails=[shop], options=provo.ucp(cart=cart())))
    with pytest.raises(TypeError, match="async: use await provo.apay"):
        provo.pay(
            UCP, rails=[ucp_client(b, sync=False)], options=provo.ucp(cart=cart(), credential=tokenize), **block("k")
        )
    with pytest.raises(ValueError, match="the instrument you pay with"):
        provo.pay(UCP, rails=[shop], options=provo.ucp(cart={"line_items": []}, credential=tokenize), **block("k"))
    assert b.completes == 0


def test_checkouts_at_once_share_one_policy_s_holds():
    """Three checkouts at once (899.00 USD each) under a budget of 1800 USD: the business holds each complete until
    two are in flight, so the third is decided, at its token, while both are held, and refused."""
    b, gate = Business(), threading.Barrier(2, timeout=10)

    def route(request):
        if request.url.path.endswith("/complete"):
            gate.wait()
        return b(request)

    limits = policy(policy_id="trip", budget={"USD": "1800"}, receipts=[])
    shop = ucp.attach(SIGNER, httpx.Client(transport=httpx.MockTransport(route)), policy=limits)
    start, done = threading.Barrier(3, timeout=10), {}

    def one(key):
        start.wait()
        try:
            done[key] = provo.pay(
                UCP,
                rails=[shop],
                options=provo.ucp(cart=cart(), credential=ucp.tokenize(shop, f"{UCP}/tokenize")),
                **block(key),
            )
        except PolicyBlocked as e:
            done[key] = e.payment

    threads = [threading.Thread(target=one, args=(f"k{i}",)) for i in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert sorted(p.receipt.status for p in done.values()) == ["policy_blocked", "settled", "settled"]
    assert limits.spent == {"USD": "1798"} and limits.held == {}


def _signing(business):
    """The business, signing each checkout it answers with (UCP's AP2 extension, negotiated): what Provo reads as on."""

    def route(request):
        r = business(request)
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else None
        if isinstance(body, dict) and body.get("id") and "totals" in body:
            body["ap2"] = {"merchant_authorization": "eyJhbGciOiJFUzI1NiJ9..c2lnbmVk"}
            return httpx.Response(r.status_code, json=body)
        return r

    return route


def test_under_ucp_s_ap2_extension_no_mandate_means_no_token_and_no_complete():
    """UCP: once the two profiles negotiate AP2 (the business signs its checkouts), "submit a completion request
    without mandates MUST result in a session failure". With no mandate, Provo asks for no credential (no token is
    issued) and sends no complete; the receipt says why (failed, validation_failed, nothing sent)."""
    b, asked = Business(), []
    shop = ucp.attach(
        SIGNER,
        httpx.Client(transport=httpx.MockTransport(_signing(b)), headers={"UCP-Agent": f'profile="{PROFILE}"'}),
        policy=policy(policy_id="t", max_per_tx={"USD": "1000"}),
    )
    options = provo.ucp(cart=cart(), credential=lambda c: asked.append(c))  # pyright: ignore[reportArgumentType]
    p = provo.pay(UCP, rails=[shop], options=options, **block("k"))
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert asked == [] and b.completes == 0
    assert r["outcome"]["status"] == "failed" and r["outcome"]["error"]["code"] == "validation_failed"
    assert "mandate_required" in r["outcome"]["error"]["message"]


def test_the_hook_refuses_a_complete_without_mandates_under_ucp_s_ap2_extension():
    """The same through the attached client alone: a complete for a signed checkout, with no mandate open, isn't
    sent (MandateRequired), whichever code sends it."""
    b = Business()
    shop = ucp.attach(
        SIGNER,
        httpx.Client(transport=httpx.MockTransport(_signing(b)), headers={"UCP-Agent": f'profile="{PROFILE}"'}),
        policy=NO_POLICY,
    )
    with provo.payment(**block("k")) as p:
        c = shop.post(f"{UCP}/checkout-sessions", json=cart()).json()  # seen in the block: signed
        with pytest.raises(ucp.MandateRequired):
            shop.post(f"{UCP}/checkout-sessions/{c['id']}/complete", json={"payment": instrument()})
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert b.completes == 0 and r["outcome"]["error"]["code"] == "validation_failed"
