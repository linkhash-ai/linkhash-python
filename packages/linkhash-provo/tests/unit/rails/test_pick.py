"""provo.pay / provo.quote (sync clients) and provo.apay / provo.aquote (async ones): one quote and
one pay for a URL, over whichever of x402 and MPP its seller offers, through the client you attached
for that rail. Offline, against both stub sellers."""

import asyncio
import dataclasses
import json
from typing import TYPE_CHECKING, cast

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")
pytest.importorskip("mpp", reason="install with: uv run --group rails ...")

import httpx
import requests
import requests.auth
from eth_account import Account
from support.clock import into_the_next_second
from support.mpp_seller import StubMppSeller, payer
from support.sdks import needs
from support.servers import Served
from support.values import present
from x402 import x402Client, x402ClientSync
from x402.mechanisms.evm.exact import register_exact_evm_client
from x402.mechanisms.evm.signers import EthAccountSigner

from linkhash import provo
from linkhash.provo import (
    NO_POLICY,
    LocalSigner,
    NoRailOffered,
    QuoteStatus,
    apay,
    aquote,
    offered_rails,
    pay,
    quote,
    verify,
)
from linkhash.provo.rails import mpp, x402

if TYPE_CHECKING:
    from lithic import Lithic

KEY = LocalSigner(bytes(range(32)))


@pytest.fixture
def mpp_seller():
    s = StubMppSeller()
    yield s
    s.close()


def _via(*rails, sync=False, policy=NO_POLICY):
    """Each rail's client, as attach() returns it, in the order given; policy: what decides its payments."""
    out = []
    for rail in rails:
        if rail == "x402":
            signer = EthAccountSigner(Account.create())
            if sync:
                out.append(x402.attach(KEY, register_exact_evm_client(x402ClientSync(), signer), policy=policy))
            else:
                out.append(x402.attach(KEY, register_exact_evm_client(x402Client(), signer), policy=policy))
        else:
            out.append(mpp.attach(KEY, [payer()], policy=policy))
    return out


def _run(coro_fn):
    return asyncio.run(coro_fn())


def test_offered_rails_reads_the_402(seller, mpp_seller):
    async def go():
        async with httpx.AsyncClient() as h:
            return [offered_rails(await h.get(u)) for u in (seller.url, mpp_seller.url)]

    assert _run(go) == [["x402"], ["mpp"]]
    v1 = httpx.Response(402, json={"x402Version": 1, "accepts": [{"scheme": "exact"}], "error": "pay"})
    both = httpx.Response(402, headers=[("PAYMENT-REQUIRED", "e30="), ("WWW-Authenticate", 'Bearer x, Payment id="1"')])
    assert offered_rails(v1) == ["x402"] and offered_rails(both) == ["x402", "mpp"]
    assert offered_rails(httpx.Response(200)) == [] and offered_rails(httpx.Response(402, json={})) == []


@pytest.mark.parametrize("which", ["x402", "mpp"])
def test_one_quote_and_one_pay_over_whichever_rail_the_seller_offers(seller, mpp_seller, which):
    url = seller.url if which == "x402" else mpp_seller.url

    async def go():
        q = await aquote(url, rails=_via("x402", "mpp"))
        p = await apay(url, rails=_via("x402", "mpp"), agent_name="trip-agent", idempotency_key="k1", prev_hash=None)
        return q, p

    q, p = _run(go)
    assert q.offer is not None
    assert q.status is QuoteStatus.OFFERED and q.rail == which and q.offer["amount"]["amount"]
    assert p.receipt is not None
    assert p.rail == which and p.receipt.status == "settled" and p.receipt.to_dict()["attempt"]["rail"] == which
    assert verify([p.receipt.to_dict()], [KEY.public_key()]).ok
    assert seller.paid == (1 if which == "x402" else 0)  # only the rail picked paid


def test_each_call_asks_the_merchant_once_and_pay_q_signs_what_it_quoted(seller):
    """The merchant's 402 names every rail it takes, with its terms: a quote and a payment ask it once, unpaid,
    whatever the options, and each rail reads that one answer; pay(q) signs the quoted terms with no new ask, so only
    its paid request is sent. Catches a rail asking again, or pay(q) asking (and so paying) terms it didn't quote."""

    def challenges(call, options=None, then_pay=False):
        s = StubMppSeller()
        try:
            q = _run(lambda: aquote(s.url, rails=_via("x402", "mpp"), options=options)) if call is aquote else None
            if call is apay or then_pay:
                to = present(q) if then_pay else s.url
                kw = {} if then_pay else {"options": options}
                p = _run(lambda: apay(to, rails=_via("x402", "mpp"), **kw, **_trip("k")))
                assert p.receipt is not None
                assert p.rail == "mpp" and p.receipt.status == "settled" and s.paid == 1
            return s.challenges
        finally:
            s.close()

    assert challenges(apay) == challenges(apay, "mpp") == challenges(apay, ["x402", "mpp"]) == 1
    assert challenges(aquote, ["x402", "mpp"]) == 1  # both rails' quotes, from the one answer
    assert challenges(aquote, ["x402", "mpp"], then_pay=True) == 1  # pay(q): no new ask

    def unpaid():
        return sum(1 for h in seller.headers_seen if "PAYMENT-SIGNATURE" not in h)

    p = pay(seller.url, rails=_via("x402", sync=True), **_trip("x1"))
    assert p.receipt is not None
    assert p.receipt.status == "settled" and unpaid() == 1 and seller.paid == 1
    q = quote(seller.url, rails=_via("x402", sync=True))
    assert unpaid() == 2  # the quote's one ask
    p = pay(q, rails=_via("x402", sync=True), **_trip("x2"))
    assert p.receipt is not None
    assert p.receipt.status == "settled" and unpaid() == 2 and seller.paid == 2  # signed what it quoted
    assert p.receipt.to_dict()["offer"] == q.offer  # the terms paid are the terms quoted


def test_pay_q_carries_the_offer_it_quoted_however_much_later_it_is_paid(seller):
    """An x402 seller gives no expiry time, only how long its terms hold: a quote counts it from when the seller's 402
    arrived, and pay(q) pays from that same answer, so its receipt carries the very offer quoted. Catches the expiry
    counted again when paying, which moves on with the clock (here a second later, so it shows)."""
    via = _via("x402", sync=True)
    q = quote(seller.url, rails=via)
    into_the_next_second()
    p = pay(q, rails=via, **_trip("later"))
    assert p.receipt is not None and p.receipt.status == "settled"
    assert p.receipt.to_dict()["offer"] == q.offer


def _trip(key):
    return {"agent_name": "trip-agent", "idempotency_key": key, "prev_hash": None}


def test_a_seller_on_none_of_the_rails_given_is_refused_before_signing(seller):
    async def go():
        q = await aquote(seller.url, rails=_via("mpp"))
        with pytest.raises(NoRailOffered) as e:
            await apay(seller.url, rails=_via("mpp"), agent_name="a", idempotency_key="k", prev_hash=None)
        return q, e.value

    q, e = _run(go)
    assert q.error is not None
    assert q.status is QuoteStatus.UNSUPPORTED and q.error.code.value == "unsupported_capability"
    assert q.error.message is not None
    assert "x402" in q.error.message and e.offered == ["x402"] and e.tried == ["mpp"]
    assert seller.paid == 0


def test_sync_clients_pay_and_quote_without_await(seller):
    q = quote(seller.url, rails=_via("x402", sync=True))
    p = pay(seller.url, rails=_via("x402", sync=True), agent_name="trip-agent", idempotency_key="k1", prev_hash=None)
    assert q.status is QuoteStatus.OFFERED and q.rail == "x402"
    assert p.receipt is not None and isinstance(p.response.raw, requests.Response)  # the sync client's own
    assert p.rail == "x402" and p.receipt.status == "settled" and p.response.status_code == 200
    assert verify([p.receipt.to_dict()], [KEY.public_key()]).ok and seller.paid == 1


def test_pay_takes_a_rail_as_a_member_and_discover_gives_one(seller):
    from linkhash.provo import Rail, discover

    p = pay(
        seller.url,
        rails=_via("x402", sync=True),
        agent_name="a",
        idempotency_key="k",
        prev_hash=None,
        options=Rail.X402,
    )
    assert p.receipt is not None
    d = p.receipt.to_dict()
    assert p.receipt.status == "settled" and p.rail == Rail.X402
    assert type(d["offer"]["rail"]) is str and type(d["agent"]["signer"]) is str  # a receipt holds plain strings
    (offer,) = discover(seller.url, rails=_via("x402", sync=True))
    assert offer.rail is Rail.X402


def test_max_bytes_holds_on_the_sync_clients_path_too(seller):
    """The sync clients you attach pay on pay()'s own path: max_bytes reads at most that much there too."""
    cut = pay(
        provo.http(seller.url, max_bytes=1),
        rails=_via("x402", sync=True),
        agent_name="a",
        idempotency_key="b",
        prev_hash=None,
    )
    assert (cut.response.content, cut.response.truncated) == (b"o", True)


def test_sync_refuses_a_seller_on_none_of_its_rails(mpp_seller):
    assert quote(mpp_seller.url, rails=_via("x402", sync=True)).status is QuoteStatus.UNSUPPORTED
    with pytest.raises(NoRailOffered) as e:
        pay(mpp_seller.url, rails=_via("x402", sync=True), agent_name="a", idempotency_key="k", prev_hash=None)
    assert e.value.offered == ["mpp"] and e.value.tried == ["x402"]


def test_each_call_takes_only_its_kind_of_client():
    """attach() marks each client with its rail and whether it's sync; the wrong kind is refused
    before anything is sent, and the error names the call to use."""
    url = "http://127.0.0.1:9/"
    with pytest.raises(TypeError, match=r"x402 client is sync: use provo.pay"):
        _run(lambda: aquote(url, rails=_via("x402", sync=True)))
    with pytest.raises(TypeError, match=r"mpp client is async: use await provo.apay"):
        quote(url, rails=_via("mpp"))
    with pytest.raises(TypeError, match=r"x402 client is sync"):  # mixed: the one that doesn't fit is named
        _run(
            lambda: apay(
                url, rails=[*_via("mpp"), *_via("x402", sync=True)], agent_name="a", idempotency_key="k", prev_hash=None
            )
        )
    with pytest.raises(TypeError, match="isn't a client Provo attached"):
        quote(url, rails=[httpx.Client()])
    with pytest.raises(TypeError, match="a list of the clients"):
        quote(url, rails={"x402": _via("x402", sync=True)[0]})  # pyright: ignore[reportArgumentType]
    with pytest.raises(ValueError, match="two x402 clients"):
        quote(url, rails=_via("x402", sync=True) * 2)


def test_an_unreachable_seller_is_unavailable():
    q = _run(lambda: aquote("http://127.0.0.1:9/", rails=_via("x402")))
    assert q.error is not None
    assert q.status is QuoteStatus.UNAVAILABLE and q.error.code.value == "rail_unavailable"
    q = quote("http://127.0.0.1:9/", rails=_via("x402", sync=True))
    assert q.error is not None
    assert q.status is QuoteStatus.UNAVAILABLE and q.error.code.value == "rail_unavailable"


# ---- discover(): which of your rails can pay a counterparty, across checkouts and cards too -------------------


class Shop(Served):
    """A UCP business at a local URL: its profile at /.well-known/ucp (checkout over REST and MCP, two payment
    handlers), and a page that asks for no payment."""

    def __init__(self, transports=("rest", "mcp"), checkout=True):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        self.written: dict | None = None  # a profile written as the test says, in place of its own
        shop = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                body = json.dumps(shop.profile() if self.path == "/.well-known/ucp" else {"page": "fares"}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

        self.transports, self.checkout = transports, checkout
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/fares"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def profile(self):
        if self.written is not None:  # a profile written as the test says
            return self.written
        services = [service(t, f"https://shop.example/ucp/{t}") for t in self.transports]
        return business_profile(services, checkout=self.checkout)


V = "2026-08-25"
CAPS = {"dev.ucp.shopping.checkout": [{"version": V, "schema": f"https://ucp.dev/{V}/schemas/shopping/checkout.json"}]}
HANDLERS = {"com.stripe": [{"id": "stripe_payments", "version": V}], "ai.linkhash": [{"id": "x402", "version": V}]}


def service(transport, endpoint) -> dict:
    return {"version": V, "transport": transport, "endpoint": endpoint}


def business_profile(services, *, checkout=True, handlers=None) -> dict:
    """A business's UCP profile, as UCP's schema has one: its services, its capabilities (checkout, unless it doesn't
    offer it) and its payment handlers."""
    caps = CAPS if checkout else {}
    return {
        "ucp": {
            "version": V,
            "services": {"dev.ucp.shopping": services},
            "capabilities": caps,
            "payment_handlers": HANDLERS if handlers is None else handlers,
        }
    }


class McpStub:
    async def call_tool(self, name, arguments=None):
        return None


def _checkout_clients():
    from support.lithic_sandbox import FakeLithic

    from linkhash.provo.rails import acp, ucp
    from linkhash.provo.rails.card.lithic import attach as lithic_attach

    rest = ucp.attach(KEY, httpx.Client(), policy=NO_POLICY)
    mcp = ucp.attach_mcp(KEY, McpStub(), policy=NO_POLICY)
    return (
        rest,
        mcp,
        acp.attach(KEY, httpx.Client(), policy=NO_POLICY),
        lithic_attach(KEY, cast("Lithic", FakeLithic()), policy=NO_POLICY),
    )


@needs("ucp_sdk")
def test_discover_reads_a_ucp_profile_and_takes_acp_and_cards_on_your_say():
    from linkhash.provo import adiscover, discover

    shop = Shop(transports=("mcp",))
    try:
        rest, mcp, acp_client, cards = _checkout_clients()
        found = discover(shop.url, rails=[acp_client, rest, cards, mcp])
        assert [(o.rail, o.evidence) for o in found] == [("ucp", "profile"), ("acp", "caller"), ("card", "caller")]
        assert found[0].client is mcp and found[0].detail == {
            "transport": "mcp",
            "endpoint": "https://shop.example/ucp/mcp",
            "handlers": ["stripe_payments", "x402"],
        }  # the REST client isn't offered: this business checks out over MCP only
        assert [o.rail for o in _run(lambda: adiscover(shop.url, rails=[rest, mcp]))] == ["ucp"]
        shop.checkout = False  # a profile without checkout: not a UCP checkout
        assert discover(shop.url, rails=[rest, mcp]) == []
    finally:
        shop.close()


@needs("ucp_sdk")
def test_discover_reads_a_profile_as_the_business_wrote_it_never_failing_on_it():
    """A profile is the business's to write: a shape Provo doesn't expect is no offer, not an error. A REST endpoint
    it names gets your client, which carries your auth=, so it must be on the business's own host (or a subdomain),
    over https unless on this machine: else no offer."""
    from linkhash.provo import discover

    shop = Shop()
    rest, *_ = _checkout_clients()
    here = shop.url.rsplit("/", 1)[0]

    def offered(services, handlers=None):
        shop.written = business_profile(services, handlers=handlers)
        return [o.detail for o in discover(shop.url, rails=[rest])]

    try:
        own = [service("rest", f"{here}/ucp")]
        assert offered(own, {"ai.linkhash": [{"id": "x402", "version": V}]}) == [
            {"transport": "rest", "endpoint": f"{here}/ucp", "handlers": ["x402"]}
        ]
        assert offered(own, {"a": "oops", "b": [{"id": "x402"}, "junk", {"id": 7}]}) == []  # not UCP's handlers
        assert offered([service("rest", "http://169.254.169.254/latest")]) == []
        assert offered([service("rest", "https://elsewhere.example/ucp")]) == []
        assert offered("not a list") == [] and offered([{"transport": "rest", "endpoint": 5}]) == []
        shop.written = {"ucp": ["not", "a", "dict"]}
        assert discover(shop.url, rails=[rest]) == []
    finally:
        shop.close()


@needs("ucp_sdk")
def test_discover_names_an_endpoint_only_over_http_s_and_over_https_off_this_machine():
    """Your clients carry your auth=: a profile's endpoint gets them only over http(s), and over plain http only on
    this machine. Over MCP the endpoint may be anywhere (same_host off), so these are what keeps it in bounds."""
    from linkhash.provo import discover

    shop = Shop()
    rest, mcp, *_ = _checkout_clients()
    here = shop.url.rsplit("/", 1)[0]

    def offered(one, rails):
        shop.written = business_profile([one])
        return [o.detail["endpoint"] for o in discover(shop.url, rails=rails)]

    try:
        assert offered(service("mcp", "https://elsewhere.example/mcp"), [mcp]) == ["https://elsewhere.example/mcp"]
        assert offered(service("mcp", "http://elsewhere.example/mcp"), [mcp]) == []  # not https
        assert offered(service("rest", here.replace("http", "ftp", 1) + "/ucp"), [rest]) == []
        assert offered(service("rest", f"{here}/ucp"), [rest]) == [f"{here}/ucp"]  # local: http
    finally:
        shop.close()


@needs("ucp_sdk")
def test_discover_a_402_names_its_own_rails_only(seller):
    from linkhash.provo import discover

    rest, mcp, acp_client, cards = _checkout_clients()
    found = discover(seller.url, rails=[cards, rest, *_via("x402", sync=True)])
    assert [(o.rail, o.evidence) for o in found] == [("x402", "402")]  # that resource sells itself over x402


@needs("ucp_sdk")
def test_pay_points_checkout_and_card_clients_to_their_params():
    """Checkout and card clients, with no option naming what to pay: pay and quote say to name one (a checkout's
    cart, a card's charge step live in provo.acp/ucp/card). A card's quote is its own: unsupported, since a card
    can't ask a price, and payable, its limit the ceiling."""
    _, _, acp_client, cards = _checkout_clients()
    with pytest.raises(TypeError, match="options: name what you may pay with"):
        quote("http://127.0.0.1:9/", rails=[acp_client])
    with pytest.raises(TypeError, match="options: name what you may pay with"):
        pay("http://127.0.0.1:9/", rails=[cards], agent_name="a", idempotency_key="k", prev_hash=None)
    q = quote("http://127.0.0.1:9/", rails=[cards], options=provo.card("card_1", charge=print))
    assert q.error is not None
    assert q.status is QuoteStatus.UNSUPPORTED and q.rail == "card" and q.error.code.value == "unsupported_capability"
    with pytest.raises(TypeError, match="isn't a client Provo attached"):
        from linkhash.provo import discover

        discover("http://127.0.0.1:9/", rails=[httpx.Client()])


def test_capabilities_say_what_each_rail_can_do():
    from linkhash.provo import capabilities

    every = capabilities()
    assert list(every) == ["x402", "mpp", "acp", "ucp", "card"]
    assert not capabilities("card").quote and capabilities("card").money_back == "issuer"
    assert capabilities("x402").money_back is None and capabilities("mpp").clients == ("async",)
    assert capabilities("ucp").money_back == "order" and capabilities("acp").money_back == "webhook"
    assert capabilities("ucp").mandate_to_merchant and capabilities("ucp").discovered_by == "profile"
    with pytest.raises(ValueError, match="unknown rail"):
        capabilities("wire")


def test_pay_raises_a_policy_s_refusal_with_its_receipt(seller):
    """As a payment() block of yours would: PolicyBlocked, nothing paid, and the refused
    receipt on the error, to keep with the others."""
    from linkhash.provo import PolicyBlocked, policy

    listed = policy(policy_id="t", merchant_allowlist=["someone-else"])
    with pytest.raises(PolicyBlocked) as refused:
        pay(
            provo.http(seller.url, timeout=10),
            rails=_via("x402", sync=True, policy=listed),
            agent_name="a",
            idempotency_key="k",
            prev_hash=None,
        )
    with pytest.raises(PolicyBlocked) as arefused:
        via = _via("x402", policy=listed)
        _run(lambda: apay(seller.url, rails=via, agent_name="a", idempotency_key="k2", prev_hash=None))
    assert seller.paid == 0
    for e in (refused.value, arefused.value):
        assert e.payment is not None
        assert e.payment.receipt is not None
        assert e.payment.rail == "x402" and e.payment.receipt.status == "policy_blocked"


@pytest.mark.parametrize("status", [403, 503])  # a 4xx and a 5xx: one path for every error status
def test_a_seller_answering_an_error_is_unavailable_not_free(seller, status):
    seller.answer = status
    q = quote(provo.http(seller.url, timeout=10), rails=_via("x402", sync=True))
    assert q.status is QuoteStatus.UNAVAILABLE, q
    assert _run(lambda: aquote(seller.url, rails=_via("x402"))).status is QuoteStatus.UNAVAILABLE


def test_the_first_look_carries_your_client_s_headers(seller):
    """A seller that asks for payment only with your API key: the unpaid first request has it too."""
    seller.needs = {"X-Api-Key": "test-key"}
    [session] = _via("x402", sync=True)
    session.headers["X-Api-Key"] = "test-key"
    assert quote(provo.http(seller.url, timeout=10), rails=[session]).status is QuoteStatus.OFFERED
    p = pay(provo.http(seller.url, timeout=10), rails=[session], agent_name="a", idempotency_key="k", prev_hash=None)
    assert p.receipt is not None
    assert p.rail == "x402" and p.receipt.status == "settled" and seller.paid == 1

    c = x402Client()
    register_exact_evm_client(c, EthAccountSigner(Account.create()))
    http = x402.attach(KEY, c, policy=NO_POLICY, headers={"X-Api-Key": "test-key"})
    assert _run(lambda: aquote(seller.url, rails=[http])).status is QuoteStatus.OFFERED


# ---- what decides the payment: the policy the clients were attached with, and mandate=, rail= as parameters -----


def _policy_ids(p) -> list:
    return [x["policyId"] for x in p.receipt.to_dict()["verdict"]["decisions"] if x["policyId"]]


def test_the_policies_a_client_is_attached_with_decide_in_the_order_given(seller):
    """attach(policy=[…]): each policy given decides in the order given (the first decides first); one refusing
    stops the payment before anything is signed. One policy needs no list."""
    from linkhash.provo import PolicyBlocked, policy

    task = policy(policy_id="task", max_per_tx={"USDC": "0.05"})
    run = policy(policy_id="run", budget={"USDC": "0.01"}, receipts=[])
    org = policy(policy_id="org", max_per_tx={"USDC": "1"})  # last in the list: it decides after them
    via = _via("x402", sync=True, policy=[task, run, org])
    p = pay(seller.url, rails=via, agent_name="a", idempotency_key="k1", prev_hash=None)
    assert p.receipt is not None
    assert p.receipt.status == "settled" and _policy_ids(p) == ["task", "run", "org"]
    with pytest.raises(PolicyBlocked, match="policy run: budget") as refused:
        pay(seller.url, rails=via, agent_name="a", idempotency_key="k2", prev_hash=None)
    assert refused.value.payment is not None
    assert refused.value.payment.receipt is not None
    assert refused.value.payment.receipt.status == "policy_blocked" and seller.paid == 1
    assert run.spent == {"USDC": "0.01"} and run.held == task.held == {}
    alone = _via("x402", sync=True, policy=task)
    one = pay(seller.url, rails=alone, agent_name="a", idempotency_key="k3", prev_hash=None)
    assert _policy_ids(one) == ["task"]  # one policy, no list needed


def test_no_policy_is_said_outright_and_pays_with_none(seller):
    """policy=NO_POLICY: the client pays with no policy deciding (its receipt names none). Leaving policy= out, or
    giving None, is a TypeError that says how to pay with none: never a payment nobody checked."""
    signer = EthAccountSigner(Account.create())
    for attach, made in (
        (x402.attach, lambda: register_exact_evm_client(x402ClientSync(), signer)),
        (mpp.attach, list),
    ):
        with pytest.raises(TypeError, match="policy"):
            attach(KEY, made())  # pyright: ignore[reportCallIssue]
        with pytest.raises(TypeError, match=r"to pay with no policy, say so: policy=provo.NO_POLICY"):
            attach(KEY, made(), policy=None)  # pyright: ignore[reportCallIssue, reportArgumentType]
    via = _via("x402", sync=True, policy=NO_POLICY)
    p = pay(seller.url, rails=via, agent_name="a", idempotency_key="k1", prev_hash=None)
    assert p.receipt is not None
    assert p.receipt.status == "settled" and _policy_ids(p) == [] and seller.paid == 1


def test_payments_at_once_given_one_policy_can_t_overspend_it(seller):
    """One policy object, deciding six payments made at once through the client it was attached with: it decides,
    holds and counts all of them."""
    from linkhash.provo import PolicyBlocked, policy

    limits = policy(policy_id="burst", budget={"USDC": "0.03"}, receipts=[])
    via = _via("x402", policy=limits)

    async def one(key):
        try:
            return await apay(seller.url, rails=via, agent_name="a", idempotency_key=key, prev_hash=None)
        except PolicyBlocked as e:
            return e.payment

    async def go():
        return await asyncio.gather(*(one(f"k{i}") for i in range(6)))

    done = _run(go)
    assert sorted(present(present(p).receipt).status for p in done) == ["policy_blocked"] * 3 + ["settled"] * 3
    assert seller.paid == 3 and limits.spent == {"USDC": "0.03"} and limits.held == {}


def test_a_quote_is_decided_by_the_policies_its_client_was_attached_with(seller):
    from linkhash.provo import policy

    spent = policy(policy_id="trip", budget={"USDC": "0.005"}, receipts=[])
    q = quote(seller.url, rails=_via("x402", sync=True, policy=spent))
    assert q.verdict is not None
    assert q.status is QuoteStatus.OFFERED and q.verdict["kind"] == "deny"
    assert [x["reasons"] for x in q.verdict["decisions"] if x["policyId"] == "trip"] == [["budget", "remaining:0.005"]]
    assert spent.held == {} and spent.spent == {} and seller.paid == 0  # a quote holds, counts and pays nothing


def test_rail_keeps_via_to_that_rail(seller):
    via = _via("x402", "mpp")

    async def go():
        with pytest.raises(NoRailOffered):  # the seller asks for x402, but only MPP may pay
            await apay(seller.url, rails=via, agent_name="a", idempotency_key="k1", prev_hash=None, options="mpp")
        q = await aquote(seller.url, rails=via, options="mpp")
        p = await apay(seller.url, rails=via, agent_name="a", idempotency_key="k2", prev_hash=None, options="x402")
        return q, p

    q, p = _run(go)
    assert p.receipt is not None
    assert q.status is QuoteStatus.UNSUPPORTED and p.rail == "x402" and p.receipt.status == "settled"
    sync = _via("x402", sync=True)
    with pytest.raises(ValueError, match="no mpp client"):
        pay(seller.url, rails=sync, agent_name="a", idempotency_key="k3", prev_hash=None, options="mpp")
    with pytest.raises(TypeError, match="not 'card'"):  # a card needs its charge step: provo.card(...)
        quote(seller.url, rails=sync, options="card")  # pyright: ignore[reportArgumentType]
    assert seller.paid == 1


def test_what_pay_refuses_before_anything_is_sent(seller):
    from linkhash.provo import policy

    sync = _via("x402", sync=True)
    limits = policy(policy_id="p", max_per_tx={"USDC": "1"})
    given: dict = {"policy": limits}  # as a dict: the type checker refuses the keyword too
    with pytest.raises(TypeError, match="unexpected keyword argument 'policy'"):  # a policy is given at attach
        pay(seller.url, rails=sync, agent_name="a", idempotency_key="k", prev_hash=None, **given)
    with pytest.raises(TypeError, match="unexpected keyword argument 'policy'"):
        quote(seller.url, rails=sync, **given)
    with pytest.raises(TypeError, match="unexpected keyword argument 'policy'"):
        _run(lambda: apay(seller.url, rails=_via("x402"), agent_name="a", idempotency_key="k", prev_hash=None, **given))
    with pytest.raises(TypeError, match="unexpected keyword argument 'policy'"):
        _run(lambda: aquote(seller.url, rails=_via("x402"), **given))
    with pytest.raises(TypeError, match=r"x402.attach\(policy=…\): what provo.policy\(\) returned"):
        _via("x402", sync=True, policy={"budget": {"USDC": "1"}})
    with pytest.raises(TypeError, match=r"x402.attach\(policy=…\): what provo.policy\(\) returned"):
        _via("x402", sync=True, policy=[limits, "budget"])
    with pytest.raises(TypeError, match=r"mpp.attach\(policy=…\): what provo.policy\(\) returned"):
        _via("mpp", policy=[])  # an empty list isn't "none": NO_POLICY says that
    with pytest.raises(TypeError, match=r"x402.attach\(policy=…\): the same policy twice"):
        _via("x402", sync=True, policy=[limits, limits])
    with pytest.raises(TypeError, match="mandates: what"):
        pay(seller.url, rails=sync, mandates="ey.j.wt", agent_name="a", idempotency_key="k", prev_hash=None)  # pyright: ignore[reportArgumentType]
    assert seller.paid == 0


def test_threads_paying_at_once_share_one_policy_s_holds(seller):
    """Three bare threads pay at once with one policy (a budget of 0.02 USDC, 0.01 a payment). The seller answers no
    paid request until two are in flight, so the third is decided while both are held, before anything is spent:
    refused by what they hold. Given at attach, the policy needs no copied context: each thread just calls."""
    import threading

    from linkhash.provo import PolicyBlocked, policy

    limits = policy(policy_id="burst", budget={"USDC": "0.02"}, receipts=[])
    seller.gate = threading.Barrier(2, timeout=10)  # each paid request waits for the other
    via, start, done = _via("x402", sync=True, policy=limits), threading.Barrier(3, timeout=10), {}

    def one(key):
        start.wait()
        try:
            done[key] = pay(seller.url, rails=via, agent_name="a", idempotency_key=key, prev_hash=None)
        except PolicyBlocked as e:
            done[key] = e.payment

    threads = [threading.Thread(target=one, args=(f"k{i}",)) for i in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert sorted(p.receipt.status for p in done.values()) == ["policy_blocked", "settled", "settled"]
    (refused,) = [p for p in done.values() if p.receipt.status == "policy_blocked"]
    reasons = [x["reasons"] for x in refused.receipt.to_dict()["verdict"]["decisions"] if x["policyId"] == "burst"]
    assert reasons == [["budget", "remaining:0"]]  # what's held counts: nothing was spent yet
    assert seller.paid == 2 and limits.spent == {"USDC": "0.02"} and limits.held == {}


# ---- reading what pay() returns -------------------------------------------------------------------------------


def test_a_mistyped_option_raises_at_the_call_before_anything_is_sent(seller):
    """pay() names the HTTP options it passes on: a typo is Python's TypeError, not a payment that quietly ran
    without its policy. Catches one taken into a catch-all and given back as p.response."""
    import pytest

    with pytest.raises(TypeError, match="polcy"):
        typo: dict = {"polcy": None}  # as a dict: the type checker refuses the keyword too
        pay(seller.url, rails=_via("x402", sync=True), agent_name="a", idempotency_key="k", prev_hash=None, **typo)
    assert seller.paid == 0 and seller.headers_seen == []


def test_the_named_http_options_reach_the_seller(seller):
    p = pay(
        provo.http(seller.url, headers={"X-Trip": "t1"}, params={"city": "Oslo"}, timeout=10),
        rails=_via("x402", sync=True),
        agent_name="a",
        idempotency_key="k",
        prev_hash=None,
    )
    assert p.ok and p.raise_for_status() is p and p.error is None
    assert all(h.get("X-Trip") == "t1" for h in seller.headers_seen)


class Waits(requests.auth.AuthBase):
    """A requests client's auth that changes nothing and keeps how long each request it was asked for waits (the
    timeout requests was given for it): seen. Provo's unpaid ask goes through a copy of the client, with its auth."""

    def __init__(self):
        self.seen = []

    def __call__(self, r):
        r.register_hook("response", lambda response, **sent: self.seen.append(sent.get("timeout")))
        return r


def test_a_requests_client_given_no_timeout_waits_the_library_s_and_never_forever(seller):
    """pay(), quote() and discover() through a sync (requests) client: every request they send (the unpaid ask, the
    paid one) carries a timeout, the library's 60 seconds when the caller gives none, the caller's own when one is
    given (also the pair that turns it off). Catches a request sent with none, which requests waits on forever."""
    [session] = via = _via("x402", sync=True)
    session.auth = waits = Waits()

    def each(to, key) -> set:
        waits.seen.clear()
        assert quote(to, rails=via).status is QuoteStatus.OFFERED
        assert pay(to, rails=via, agent_name="a", idempotency_key=key, prev_hash=None).ok
        assert len(waits.seen) >= 3  # the quote's ask, the payment's, and the paid request
        return set(waits.seen)

    assert each(seller.url, "k1") == {60}
    assert each(provo.http(seller.url, timeout=7), "k2") == {7}
    assert each(provo.http(seller.url, timeout=(None, None)), "k3") == {(None, None)}  # the caller's: no timeout
    waits.seen.clear()
    assert [o.rail for o in provo.discover(seller.url, rails=via)] == ["x402"]
    assert waits.seen == [60]


def test_a_payment_that_didn_t_settle_says_so_one_way(seller):
    """ok and raise_for_status() read the receipt: a refusal or a lost reply isn't ok, and raise_for_status() raises
    PaymentNotSettled, with the block on it. The receipt says why: receipt.outcome, receipt.error."""
    import pytest

    from linkhash.provo import PaymentNotSettled

    seller.mode = "lost"
    p = pay(seller.url, rails=_via("x402", sync=True), agent_name="a", idempotency_key="k1", prev_hash=None)
    assert p.receipt is not None
    assert p.receipt.error is not None
    assert not p.ok and p.receipt.status == "settlement_unknown" and p.receipt.error["retryAction"] == "reconcile_first"
    assert p.receipt.error["message"] == "no settlement reply (HTTP 502)"  # what the seller answered instead
    with pytest.raises(PaymentNotSettled, match="settlement_unknown") as e:
        p.raise_for_status()
    assert e.value.payment is p and "error=" in repr(p.receipt)
    seller.mode = "refuse"
    p = pay(seller.url, rails=_via("x402", sync=True), agent_name="a", idempotency_key="k2", prev_hash=None)
    assert p.receipt is not None
    assert not p.ok and p.receipt.outcome["status"] == "failed"


def test_the_rail_s_own_cap_raises_as_a_policy_does(seller):
    """A refusal before signing raises PolicyBlocked whoever refused: your policy, the user's mandate, or the
    rail's own cap (here the x402 SDK's spend controls, $1 by default)."""
    import pytest

    from linkhash.provo import PolicyBlocked

    seller.price = "5000000"  # 5 USDC, over the SDK's default cap
    with pytest.raises(PolicyBlocked, match="x402 SDK") as e:
        pay(seller.url, rails=_via("x402", sync=True), agent_name="a", idempotency_key="k", prev_hash=None)
    assert e.value.payment is not None
    assert e.value.payment.receipt is not None
    assert e.value.payment.receipt.status == "policy_blocked" and seller.paid == 0


def test_each_receipt_is_one_info_line_and_a_refusal_states_its_numbers(seller, caplog):
    """The "linkhash.provo" logger says what each payment came to (INFO), and a policy's refusal says why with its
    numbers. The rail's own allow names its control (PRF §3.5), never an unnamed decision with no policy."""
    import logging

    import pytest

    from linkhash.provo import PolicyBlocked, policy

    with caplog.at_level(logging.INFO, logger="linkhash.provo"):
        p = pay(seller.url, rails=_via("x402", sync=True), agent_name="a", idempotency_key="k1", prev_hash=None)
    said = [(r.name, r.getMessage()) for r in caplog.records]  # the logger names Provo: the line doesn't again
    assert p.receipt is not None
    assert ("linkhash.provo", f"receipt {p.receipt.receipt_id} · x402 · settled · 0.01 USDC · k1") in said
    tight = policy(policy_id="p1", max_per_tx={"USDC": "0.005"})
    with pytest.raises(PolicyBlocked, match=r"per_tx_cap \(0.01 USDC is over max_per_tx 0.005 USDC\)") as e:
        pay(
            seller.url,
            rails=_via("x402", sync=True, policy=tight),
            agent_name="a",
            idempotency_key="k2",
            prev_hash=None,
        )
    assert e.value.payment is not None
    assert e.value.payment.receipt is not None
    decisions = e.value.payment.receipt.to_dict()["verdict"]["decisions"]
    assert [d["reasons"] for d in decisions] == [["x402 SDK spend controls: within"], ["per_tx_cap"]]
    usd = policy(policy_id="p2", max_per_tx={"USD": "1"})
    with pytest.raises(PolicyBlocked, match="the payment is in USDC, and the policy counts USD: nothing is converted"):
        pay(seller.url, rails=_via("x402", sync=True, policy=usd), agent_name="a", idempotency_key="k3", prev_hash=None)


@pytest.mark.parametrize("expires", ["0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59-01:00"])
def test_an_offer_expiry_outside_the_years_utc_reads_is_left_to_the_seller(seller, expires):
    """A seller writes the offer's expiry. Catches one at the edge of the years, which leaves them in UTC, crashing
    pay(q) with an OverflowError: an expiry that can't be read is the seller's to enforce."""
    via = _via("x402", sync=True)
    q = quote(seller.url, rails=via)
    assert q.offer is not None
    odd = dataclasses.replace(q, offer={**q.offer, "expires": expires})
    p = pay(odd, rails=via, **_trip(f"odd-expiry-{expires[:4]}"))
    assert p.receipt is not None and p.receipt.status == "settled"


def test_a_quote_whose_offer_has_expired_isn_t_paid(seller):
    """Catches pay(q) signing terms the seller no longer holds to."""
    via = _via("x402", sync=True)
    q = quote(seller.url, rails=via)
    assert q.offer is not None
    old = dataclasses.replace(q, offer={**q.offer, "expires": "2020-01-01T00:00:00Z"})
    with pytest.raises(provo.QuoteNotPayable, match="has expired"):
        pay(old, rails=via, **_trip("expired"))
    assert seller.paid == 0
