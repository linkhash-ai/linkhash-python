"""What the checkout rails (ACP, UCP) record when complete goes wrong: a client attached twice is
refused, a complete that never connected is failed (nothing was sent), an accepted complete
whose reply can't be read is unknown (resolve() then settles it), a completed order without a
currency still gets its receipt, and resolve() returns None while the merchant can't be
reached. Also UCP's quote checks the checkout's own merchant, as complete does, and UCP's JCS
writes large integers as ECMAScript does. Offline."""

import asyncio
import contextlib
import socket

import pytest

httpx = pytest.importorskip("httpx", reason="install with: uv run --group rails ...")

from linkhash.core import canonicalize  # noqa: E402
from support.checkout_shop import BASE, COMPLETE, Shop  # noqa: E402
from support.sdks import CHECKOUT_RAILS, needs  # noqa: E402
from support.values import present  # noqa: E402

from linkhash import provo  # noqa: E402
from linkhash.provo import NO_POLICY, LocalSigner, PolicyBlocked, payment, policy  # noqa: E402
from linkhash.provo.rails import acp, ucp  # noqa: E402
from linkhash.provo.spec.verdicts import deciding  # noqa: E402

SIGNER = LocalSigner(bytes(range(32)))
RAILS = {"acp": acp, "ucp": ucp}
SESSIONS = {"dear": {"total": 89900, "merchant": "shop_bad"}, "cheap": {"total": 1000, "merchant": "shop_ok"}}

# what each rail's option needs besides the checkout: UCP's instrument, which the credential goes on
NAMED: dict[str, dict] = {"acp": {}, "ucp": {"cart": {"payment": COMPLETE["ucp"]["payment"]}}}


def shop(rail):
    s = Shop(rail, SESSIONS)
    return s, s.client(RAILS[rail].attach, SIGNER)


def complete(s, http, rail, sid="dear"):
    with payment(agent_name="a", idempotency_key=f"k-{sid}", prev_hash=None) as p:
        http.get(f"/{s.path}/{sid}")
        http.post(f"/{s.path}/{sid}/complete", json=COMPLETE[rail])
    assert p.receipt is not None
    return p.receipt.to_dict()


@pytest.mark.parametrize("rail", CHECKOUT_RAILS)
def test_a_client_is_attached_once(rail):
    s = Shop(rail, SESSIONS)
    http = httpx.Client(base_url=BASE, transport=httpx.MockTransport(s))
    RAILS[rail].attach(SIGNER, http, policy=NO_POLICY)
    with pytest.raises(ValueError, match="already attached"):
        RAILS[rail].attach(SIGNER, http, policy=NO_POLICY)
    r = complete(s, http, rail)  # one attachment: it pays
    assert s.completes == ["dear"] and r["outcome"]["status"] == "settled"


@needs("ucp_sdk")
def test_an_mcp_session_is_attached_once():
    class Session:
        async def call_tool(self, name, arguments=None):
            return None

    session = Session()
    ucp.attach_mcp(SIGNER, session, policy=NO_POLICY)
    with pytest.raises(ValueError, match="already attached"):
        ucp.attach_mcp(SIGNER, session, policy=NO_POLICY)


@pytest.mark.parametrize("rail", CHECKOUT_RAILS)
def test_a_complete_that_never_connected_is_failed(rail):
    """Nothing reached the merchant, so nothing can have been paid: failed, try again."""
    s, http = shop(rail)
    s.complete_with = "unreachable"
    with pytest.raises(httpx.ConnectError), payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        http.get(f"/{s.path}/dear")
        http.post(f"/{s.path}/dear/complete", json=COMPLETE[rail])
    assert p.receipt is not None
    o = p.receipt.to_dict()["outcome"]
    assert s.completes == [] and o["status"] == "failed", o
    assert o["error"]["code"] == "rail_unavailable" and o["error"]["retryAction"] == "retry_same_key"


@pytest.mark.parametrize("sync", [True, False], ids=["pay", "apay"])
@pytest.mark.parametrize("rail", CHECKOUT_RAILS)
def test_a_complete_that_never_connected_is_failed_through_pay_too(rail, sync):
    """pay() and apay() keep the error on the payment rather than raise it. Catches it lost to the receipt, which then
    says the payment may have gone through."""
    s = Shop(rail, SESSIONS)
    s.complete_with = "unreachable"
    transport = httpx.MockTransport(s)
    client = httpx.Client(transport=transport) if sync else httpx.AsyncClient(transport=transport)
    http = RAILS[rail].attach(SIGNER, client, policy=NO_POLICY)
    given = COMPLETE["acp"]["payment_data"] if rail == "acp" else {"type": "token", "token": "t"}
    option = getattr(provo, rail)(checkout="cheap", credential=lambda _: given, **NAMED[rail])
    call = {"rails": [http], "options": option, "agent_name": "a", "idempotency_key": "k", "prev_hash": None}
    p = provo.pay(BASE, **call) if sync else asyncio.run(provo.apay(BASE, **call))
    assert isinstance(p.error, httpx.ConnectError) and s.completes == []
    o = present(p.receipt).to_dict()["outcome"]
    assert (o["status"], o["error"]["code"]) == ("failed", "rail_unavailable"), o


def test_a_checkout_waiting_for_a_person_s_approval_counts_toward_the_budget():
    """ACP's pending_approval comes after complete: the payment data was sent, and the order may still be placed.
    Catches it counted as nothing, as when your own policy asks before anything is signed: a second checkout then
    passes the same budget."""
    s = Shop("acp", {"one": {"total": 1000, "merchant": "m"}, "two": {"total": 1000, "merchant": "m"}})
    s.complete_with = "approval"
    budget = policy(policy_id="trip", budget={"USD": "15"}, receipts=[])
    http = s.client(acp.attach, SIGNER, policy=budget)
    first = complete(s, http, "acp", "one")
    with pytest.raises(PolicyBlocked):
        complete(s, http, "acp", "two")
    assert s.completes == ["one"]
    assert (first["outcome"]["status"], first["outcome"]["pendingReason"]) == ("pending", "counterparty")


def test_a_refused_connection_through_a_real_transport_is_failed():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]  # closed again: nothing listens there
    client = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=10)  # Windows retries a refused connect ~2 s
    http = acp.attach(SIGNER, client, policy=NO_POLICY)
    with pytest.raises(httpx.ConnectError), payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        http.post("/checkout_sessions/cs_1/complete", json=COMPLETE["acp"])
    assert p.receipt is not None
    assert p.receipt.status == "failed"


@pytest.mark.parametrize("rail", CHECKOUT_RAILS)
def test_another_call_s_connection_error_doesn_t_unsend_the_complete(rail):
    """The complete's reply was lost, then a different call failed to connect: the complete may
    have reached the merchant, so its receipt stays unknown."""

    def down(request):
        raise httpx.ConnectError("connection refused", request=request)

    s, http = shop(rail)
    s.complete_with = "lost"
    with pytest.raises(httpx.ConnectError), payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        http.get(f"/{s.path}/dear")
        with contextlib.suppress(httpx.ReadTimeout):
            http.post(f"/{s.path}/dear/complete", json=COMPLETE[rail])
        httpx.Client(transport=httpx.MockTransport(down)).get("https://elsewhere.example/")
    assert p.receipt is not None
    assert s.completes == ["dear"] and p.receipt.status == "settlement_unknown"


@pytest.mark.parametrize("reply", ["html", "not-a-checkout"])
@pytest.mark.parametrize("rail", CHECKOUT_RAILS)
def test_an_accepted_complete_whose_reply_can_t_be_read_is_unknown(rail, reply):
    s, http = shop(rail)
    s.complete_with = reply
    r = complete(s, http, rail)
    assert s.completes == ["dear"] and r["outcome"]["status"] == "settlement_unknown", r["outcome"]
    later = RAILS[rail].resolve(r, prev_hash=r["receiptHash"], signer=SIGNER, http=http)
    assert later is not None and later.status == "settled"  # the merchant's GET says it completed


def test_a_completed_acp_order_without_a_currency_gets_its_receipt():
    """The reply names the order but not its currency: the offer the agent checked says the amount."""
    s, http = shop("acp")
    s.complete_with = "no-currency"
    r = complete(s, http, "acp")
    assert r["outcome"]["status"] == "settled" and r["amountSettled"]["amount"] == "899"
    assert r["offer"]["amount"]["amount"] == "899"


@needs("ucp_sdk")
def test_a_completed_ucp_reply_without_a_currency_isn_t_a_checkout_until_it_s_read_again():
    """UCP's schema requires a checkout's currency: a reply without one isn't a UCP checkout, so it can't say what
    it settled (unknown, saying what's missing), and resolve() settles it from the checkout as the business shows it
    then. Catches a reply UCP's SDK doesn't read taken as the order's receipt."""
    s, http = shop("ucp")
    s.complete_with = "no-currency"
    r = complete(s, http, "ucp")
    assert r["outcome"]["status"] == "settlement_unknown" and r["amountSettled"] is None
    assert r["outcome"]["error"]["message"] == "the business's reply isn't a UCP checkout (currency: missing)"
    later = present(ucp.resolve(r, prev_hash=r["receiptHash"], signer=SIGNER, http=http)).to_dict()
    assert later["outcome"]["status"] == "settled" and later["amountSettled"] == {"amount": "899", "currency": "USD"}


def lost_receipt(rail):
    s, http = shop(rail)
    s.complete_with = "lost"
    with pytest.raises(httpx.ReadTimeout), payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        http.get(f"/{s.path}/dear")
        http.post(f"/{s.path}/dear/complete", json=COMPLETE[rail])
    assert p.receipt is not None
    return p.receipt.to_dict()


@pytest.mark.parametrize(  # one path for every transport error: not reached at all, or no reply read
    "rail,error",
    [
        pytest.param("acp", httpx.ConnectError, id="acp"),
        pytest.param("ucp", httpx.ReadTimeout, id="ucp", marks=needs("ucp_sdk")),
    ],
)
def test_resolve_waits_while_the_merchant_can_t_be_reached(rail, error):
    r = lost_receipt(rail)

    def down(request):
        raise error("no answer", request=request)

    mod = RAILS[rail]
    assert (
        mod.resolve(
            r, prev_hash=r["receiptHash"], signer=SIGNER, http=httpx.Client(transport=httpx.MockTransport(down))
        )
        is None
    )

    async def later():
        async with httpx.AsyncClient(transport=httpx.MockTransport(down)) as http:
            return await mod.aresolve(r, prev_hash=r["receiptHash"], signer=SIGNER, http=http)

    assert asyncio.run(later()) is None


@needs("ucp_sdk")
def test_ucp_s_quote_is_decided_on_the_checkout_it_quotes():
    from support.checkout_shop import BASE

    from linkhash.provo import policy

    s = Shop("ucp", SESSIONS)
    http = s.client(ucp.attach, SIGNER, policy=policy(policy_id="t", merchant_allowlist=[f"{BASE}/{s.path}/cheap"]))
    ok, other = ucp.quote(http, "cheap"), ucp.quote(http, "dear")
    assert ok.verdict is not None
    assert ok.verdict["kind"] == "allow", ok.verdict
    assert other.verdict is not None
    assert other.verdict["kind"] == "deny" and present(deciding(other.verdict))["reasons"] == [
        "merchant_not_in_allowlist"
    ]
    assert complete(s, http, "ucp", "cheap")["outcome"]["status"] == "settled"  # as its quote said


@pytest.mark.parametrize(
    "value, written",
    [
        (2**53, b"9007199254740992"),
        (2**53 + 1, b"9007199254740992"),  # read as the nearest double
        (2**60, b"1152921504606847000"),
        (10**21, b"1e+21"),
        (-(10**21), b"-1e+21"),
        (123, b"123"),
    ],
)
def test_ucp_jcs_writes_integers_as_ecmascript_does(value, written):
    assert canonicalize({"total": value}, allow_floats=True) == b'{"total":' + written + b"}"


@pytest.mark.parametrize("rail", CHECKOUT_RAILS)
def test_a_checkout_whose_total_can_t_be_read_quotes_as_unavailable(rail):
    """Catches a checkout with a currency but no readable total read as an offer (or failing on it)."""
    import httpx

    from linkhash import provo
    from linkhash.provo import LocalSigner
    from linkhash.provo.rails import acp, ucp

    if rail == "ucp":
        from support.ucp_business import BASE, UCP_AGENT, Business

        shop, attach, opt, headers = Business(total="lots"), ucp.attach, provo.ucp(cart={"line_items": []}), UCP_AGENT
    else:
        from support.acp_merchant import BASE, Merchant

        shop, attach, headers = Merchant(), acp.attach, {}
        shop.total = "lots"
        opt = provo.acp(cart={"items": [{"id": "pass", "quantity": 1}]})
    client = attach(
        LocalSigner(bytes(range(32))),
        httpx.Client(base_url=BASE, headers=headers, transport=httpx.MockTransport(shop)),
        policy=NO_POLICY,
    )
    q = provo.quote(BASE, rails=[client], options=opt)
    assert q.status.value == "unavailable" and q.offer is None


@pytest.mark.parametrize(
    ("rail", "answer"),
    [
        ("acp", 500),
        pytest.param("ucp", 500, marks=needs("ucp_sdk")),
        pytest.param("ucp", "completed", marks=needs("ucp_sdk")),
    ],
)
def test_a_cancel_the_merchant_didn_t_make_isn_t_cancelled(rail, answer):
    """A cancel that failed, or came once the order was placed: the receipt can't say the checkout was cancelled."""
    s, http = shop(rail)
    s.cancel_with = answer
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        http.get(f"/{s.path}/dear")
        http.post(f"/{s.path}/dear/cancel", json={})
    o = present(p.receipt).to_dict()["outcome"]
    assert s.cancels == ["dear"] and o["status"] == "failed" and o["error"]["code"] == "validation_failed"


@pytest.mark.parametrize("rail", CHECKOUT_RAILS)
def test_a_late_reply_to_another_checkout_s_cancel_isn_t_the_complete_s(rail):
    """One checkout's cancel is answered only after another's complete was sent, and lost: the complete stays unknown.
    Catches the cancel's reply read as the complete's, so an order that may be placed is recorded as failed."""
    s = Shop(rail, SESSIONS)
    s.complete_with = "lost"

    async def go():
        canceling, completed = asyncio.Event(), asyncio.Event()

        async def answer(request):
            if request.url.path.endswith("/cancel"):
                canceling.set()
                await completed.wait()
            return s(request)

        client = httpx.AsyncClient(base_url=BASE, transport=httpx.MockTransport(answer))
        http = RAILS[rail].attach(SIGNER, client, policy=NO_POLICY)
        with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
            await http.get(f"/{s.path}/dear")
            await http.get(f"/{s.path}/cheap")
            cancel = asyncio.create_task(http.post(f"/{s.path}/cheap/cancel", json={}))
            await canceling.wait()
            with contextlib.suppress(httpx.ReadTimeout):
                await http.post(f"/{s.path}/dear/complete", json=COMPLETE[rail])
            completed.set()
            await cancel
        return present(p.receipt).to_dict()

    r = asyncio.run(go())
    assert (s.completes, s.cancels) == (["dear"], ["cheap"])
    assert r["outcome"]["status"] == "settlement_unknown" and r["railDetail"]["sessionId"] == "dear"
