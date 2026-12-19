"""UCP is read through its official SDK (ucp-sdk: UCP's schemas as pydantic models): a business's checkouts, the
orders they place, and its profile. What UCP's SDK doesn't read as one isn't one: such a checkout is never paid or
quoted, such an order has no adjustments to read, and without the SDK the rail can't be attached. Offline, against
in-memory businesses."""

import sys

import pytest

httpx = pytest.importorskip("httpx", reason="install with: uv run --group rails ...")
pytest.importorskip("ucp_sdk", reason="install with: uv run --group rails ...")

from support.ucp_business import BASE, UCP_AGENT, Business, instrument  # noqa: E402

from linkhash import provo  # noqa: E402
from linkhash.provo import NO_POLICY, LocalSigner, QuoteStatus, check_refunds, payment, policy  # noqa: E402
from linkhash.provo.rails import ucp  # noqa: E402

SIGNER = LocalSigner(bytes(range(32)))


def cart():
    return {"line_items": [{"item": {"id": "fares"}, "quantity": 1}], "payment": instrument()}


def without(field: str):
    """A business whose checkouts leave out field, which UCP's schema requires of every checkout."""

    class Partial(Business):
        def checkout(self, *a, **kw):
            return {k: v for k, v in super().checkout(*a, **kw).items() if k != field}

    return Partial()


def test_read_checkout_reads_a_checkout_as_ucp_s_sdk_does_and_says_why_not():
    """Catches a checkout read without UCP's SDK, or a refusal that quotes the business's values."""
    checkout, why = ucp.read_checkout(Business(1250).checkout("ready_for_complete"))
    assert why is None and checkout is not None
    assert (checkout.status, checkout.currency, [t.amount for t in checkout.totals]) == (
        "ready_for_complete",
        "USD",
        [1250, 1250],
    )
    secret = {**Business().checkout(), "status": "shipped-to-4242"}  # a status UCP doesn't declare
    del secret["links"]
    checkout, why = ucp.read_checkout(secret)
    assert checkout is None and why == "status: literal_error; links: missing" and "4242" not in why
    assert ucp.read_checkout("not a checkout") == (None, "not a JSON object")


@pytest.mark.parametrize("field", ["totals", "links", "currency"])
def test_a_checkout_ucp_s_sdk_doesn_t_read_is_never_paid(field):
    """The business opens a checkout without what UCP requires of one: pay() passes the option over, saying what
    UCP's schema found, and nothing is asked for or completed. Catches a payment of a checkout UCP's SDK doesn't
    read as one."""
    b = without(field)
    shop = ucp.attach(
        SIGNER,
        httpx.Client(base_url=BASE, headers=UCP_AGENT, transport=httpx.MockTransport(b)),
        policy=policy(policy_id="trip", budget={"USD": "1000"}, receipts=[]),
    )
    asked = []
    step = lambda c: asked.append(c) or {"type": "token", "token": "tok"}  # noqa: E731
    with pytest.raises(provo.NoRailOffered, match=rf"the business's reply isn't a UCP checkout \({field}: missing\)"):
        provo.pay(
            BASE,
            rails=[shop],
            options=provo.ucp(cart=cart(), credential=step),
            agent_name="trip-agent",
            idempotency_key="k1",
            prev_hash=None,
        )
    assert asked == [] and b.completes == 0


def test_a_checkout_ucp_s_sdk_doesn_t_read_is_quoted_as_unavailable_saying_why():
    """Catches a quote offered from a checkout UCP's SDK doesn't read as one."""
    b = without("links")
    shop = ucp.attach(
        SIGNER, httpx.Client(base_url=BASE, headers=UCP_AGENT, transport=httpx.MockTransport(b)), policy=NO_POLICY
    )
    q = ucp.quote(shop, "chk_1")
    assert q.status is QuoteStatus.UNAVAILABLE and q.offer is None
    assert q.error is not None and q.error.message == "the business's reply isn't a UCP checkout (links: missing)"


def test_an_order_ucp_s_sdk_doesn_t_read_has_no_adjustments_to_read():
    """Get Order's answer is read through UCP's SDK: one it doesn't read as an order raises, saying what UCP's schema
    found, rather than reading refunds out of it. Catches money back read from a reply that isn't UCP's order."""

    class NoOrder(Business):
        def order(self, order_id):
            return {k: v for k, v in super().order(order_id).items() if k != "checkout_id"}

    b = NoOrder()
    shop = ucp.attach(
        SIGNER, httpx.Client(base_url=BASE, headers=UCP_AGENT, transport=httpx.MockTransport(b)), policy=NO_POLICY
    )
    with payment(agent_name="trip-agent", idempotency_key="k", prev_hash=None) as p:
        c = shop.post("/checkout-sessions", json={}).json()
        shop.post(f"/checkout-sessions/{c['id']}/complete", json={"payment": instrument()})
    b.adjustments = [
        {"id": "adj_1", "type": "refund", "status": "completed", "totals": [{"type": "total", "amount": -3000}]}
    ]
    with pytest.raises(ValueError, match=r"the business's answer isn't a UCP order \(checkout_id: missing\)"):
        assert p.receipt is not None
        ucp.money_back(p.receipt.to_dict(), http=shop)
    assert p.receipt is not None
    report = check_refunds([p.receipt.to_dict()], ucp_http=shop)  # the lookup says it couldn't read it
    assert report.found == [] and [r for r, _ in report.unchecked] == [p.receipt.receipt_id]


class Session:
    """An MCP client session, as attach_mcp takes one (an async call_tool)."""

    async def call_tool(self, name, arguments=None):
        return None


UCP_SDK = r'pip install "ucp-sdk==\d+\.\d+\.\d+"$'  # pinned, as the guide installs it
AP2_SDK = r'pip install "ap2 @ git\+https://github\.com/google-agentic-commerce/AP2@[0-9a-f]{40}"$'  # its commit


def test_without_ucp_s_sdk_the_rail_can_t_be_attached_and_says_what_to_install(monkeypatch):
    """Every reply is read through UCP's SDK: without it, attaching raises ImportError, saying what to install,
    pinned as the guide installs it, before any call. Catches a rail that would read UCP by hand without its SDK,
    or a hint left unpinned."""
    monkeypatch.setitem(sys.modules, "ucp_sdk", None)  # its import fails, as without it
    with pytest.raises(ImportError, match=r"^ucp\.attach needs UCP's SDK: " + UCP_SDK):
        ucp.attach(SIGNER, httpx.Client(), policy=NO_POLICY)
    with pytest.raises(ImportError, match=r"^ucp\.attach_mcp needs UCP's SDK: " + UCP_SDK):
        ucp.attach_mcp(SIGNER, Session(), policy=NO_POLICY)


def test_without_ap2_s_sdk_the_business_s_keys_can_t_be_attached_and_say_what_to_install(monkeypatch):
    """AP2's SDK checks the business's signature on each checkout: without it, attaching with the business's keys
    (as given, or a function for them) raises ImportError, saying what to install, before any call, over REST and
    MCP, as checking a checkout by hand does; with no keys, nothing needs it. Catches a missing SDK found only at
    complete, where it read as a signature that didn't verify."""
    for name in ("ap2", "ap2.sdk", "ap2.sdk.jwt_helper"):
        monkeypatch.setitem(sys.modules, name, None)  # its import fails, as without it
    key = {"kty": "EC", "crv": "P-256", "x": "AAAA", "y": "AAAA", "kid": "shop-2026"}  # never read: refused first
    needs = r" needs AP2's SDK, which checks the business's signature: " + AP2_SDK
    for keys in ([key], lambda url: [key]):
        with pytest.raises(ImportError, match=r"^ucp\.attach with business_keys" + needs):
            ucp.attach(SIGNER, httpx.Client(), policy=NO_POLICY, business_keys=keys)
        with pytest.raises(ImportError, match=r"^ucp\.attach_mcp with business_keys" + needs):
            ucp.attach_mcp(SIGNER, Session(), policy=NO_POLICY, business_keys=keys)
    with pytest.raises(ImportError, match=r"^ucp\.verify_merchant_authorization" + needs):
        ucp.verify_merchant_authorization({"ap2": {"merchant_authorization": "e30..c2ln"}}, [key])
    assert (
        ucp.attach(SIGNER, httpx.Client(), policy=NO_POLICY, business_keys=None) is not None
    )  # no keys: nothing is checked
    assert ucp.attach_mcp(SIGNER, Session(), policy=NO_POLICY, business_keys=[]) is not None
