"""provo.setup() for the checkouts and the cards: ucp and acp, each with its credential step (the handler's
tokenizer, the payment provider's delegate_payment), and card.stripe and card.lithic, so pay(), quote() and apay()
take them from the config as they take x402 and MPP, with no attach() of yours. Offline: the checkouts against a local
stand-in over real HTTP (the config makes its own clients), the issuers' SDK clients against in-memory ones."""

import asyncio
import gc
import json
import sys
import threading
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

stripe = pytest.importorskip("stripe", reason="install with: uv run --group rails ...")
lithic = pytest.importorskip("lithic", reason="install with: uv run --group rails ...")

import httpx  # noqa: E402
from linkhash.core.signing import verify_signature  # noqa: E402
from support.guide_stand_ins import RailsStub  # noqa: E402
from support.issuer_servers import lithic_server, stripe_server  # noqa: E402
from support.lithic_sandbox import FakeLithic  # noqa: E402
from support.sdks import needs  # noqa: E402
from support.stripe_issuing import FakeIssuing  # noqa: E402
from support.stripe_tokens import HANDLER, SELLER, StripeTokens  # noqa: E402
from support.values import present  # noqa: E402

from linkhash import provo  # noqa: E402
from linkhash.provo import NO_POLICY, LocalSigner, Money, PolicyBlocked, policy, verify  # noqa: E402
from linkhash.provo.rails import ucp  # noqa: E402

SIGNER = LocalSigner(bytes(range(32)))
PROFILE = "https://agent.example/.well-known/ucp"
METHOD = {"type": "card", "display_brand": "visa", "display_last4": "4242"}
FARE = {"line_items": [{"id": "fares", "quantity": 1}]}


@pytest.fixture
def issuers():
    """Starts an issuer's stand-in server (support.issuer_servers), closed after the test."""
    started = []

    def start(server):
        started.append(server)
        return server

    yield start
    for server in started:
        server.close()


@pytest.fixture
def stub():
    s = RailsStub(total=1000)  # each checkout: 10.00 USD
    yield s
    s.close()
    s.server.server_close()


def room() -> dict:
    instrument = {"id": "card-1", "handler_id": "stripe_payments", "type": "card", "selected": True}
    return {"line_items": [{"item": {"id": "fares"}, "quantity": 1}], "payment": {"instruments": [instrument]}}


@pytest.fixture
def tokens(monkeypatch):
    """A stand-in for Stripe's issued-tokens API, where the agent's Stripe account issues each shared payment token."""
    monkeypatch.setenv("AGENT_STRIPE", "sk_test_agent")
    s = StripeTokens()
    yield s
    s.close()


def config(stub, tokens, **more) -> dict:
    """UCP and ACP at the stand-in, each paid with a shared payment token from the agent's Stripe account (the
    config's stripe), issued at the stand-in for Stripe's API; the business's checkouts take Stripe's handler."""
    stub.business.handlers = {"com.stripe.payments": [HANDLER]}
    account = {
        "secret_key": {"env": "AGENT_STRIPE"},
        "base_url": tokens.url,
        "shared_payment_tokens": {"payment_method_id": "pm_card_visa"},
    }
    return {
        "agent": {"name": "trip-agent"},
        "stripe": account,
        "ucp": {"platform_profile_url": PROFILE},
        "acp": {},
        **more,
    }


def block(key):
    return {"idempotency_key": key, "prev_hash": None}


def sent(stub, ending) -> list:
    """The requests the stand-in was sent whose path ends so: (method, path, headers in lower case, body)."""
    return [(m, p, {k.lower(): v for k, v in h.items()}, b) for m, p, h, b in stub.seen if p.endswith(ending)]


class Held:
    """The stand-in's UCP business, holding each complete until `parties` of them are in flight at once."""

    def __init__(self, business, parties):
        self.business, self.gate = business, threading.Barrier(parties, timeout=10)

    def __call__(self, request):
        if request.url.path.endswith("/complete"):
            self.gate.wait()
        return self.business(request)

    def __getattr__(self, name):
        return getattr(self.business, name)


def test_a_ucp_checkout_from_the_config_in_one_call(stub, tokens):
    """The config's credential step: the agent's Stripe account issues a token for the checkout, to the business's
    Stripe profile its handler names, at its total."""
    rails = provo.setup(config(stub, tokens), policy=NO_POLICY, signer=SIGNER)
    url = f"{stub.url}/ucp"
    p = provo.pay(url, rails=rails, options=provo.ucp(cart=room()), **block("u1"))
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert p.rail == "ucp" and r["outcome"]["status"] == "settled" and stub.business.completes == 1
    assert r["agent"]["name"] == "trip-agent" and r["intent"]["maxMoney"] == {"amount": "10", "currency": "USD"}
    (issued,) = tokens.issued  # one token, at Stripe's API: for the checkout's total, to the business's profile
    assert (
        issued["fields"]["usage_limits[max_amount]"] == "1000" and issued["fields"]["usage_limits[currency]"] == "usd"
    )
    assert issued["fields"]["seller_details[network_business_profile]"] == SELLER
    assert issued["auth"] == "Bearer sk_test_agent"  # the config's key
    ucp_calls = [h for _, path, h, _ in sent(stub, "") if path.startswith("/ucp/")]
    assert len(ucp_calls) == 2 and all(h["ucp-agent"] == f'profile="{PROFILE}"' for h in ucp_calls)
    q = provo.quote(
        url, rails=rails, options=provo.ucp(cart=room())
    )  # the quote opens a checkout: pay() completes that one
    paid = provo.pay(url, rails=rails, options=provo.ucp(cart=room(), checkout=q), **block("u2"))
    assert paid.receipt is not None
    assert paid.checkout is not None
    assert q.status.value == "offered" and paid.receipt.status == "settled" and paid.checkout["id"] == q.checkout
    assert verify([r], [SIGNER.public_key()]).ok
    assert all(type(x["rail"]) is str for x in rails.list_rails())  # rows are data: plain strings
    assert [x["status"] for x in rails.list_rails()] == [
        "unconfigured",
        "unconfigured",
        "configured",
        "configured",
        "unconfigured",
    ]


def test_an_acp_checkout_from_the_config_with_the_agent_s_stripe_token(stub, tokens):
    """ACP's token from the agent's Stripe account is for one merchant's Stripe profile: name it (merchant=)."""
    rails = provo.setup(config(stub, tokens), policy=NO_POLICY, signer=SIGNER)
    url = f"{stub.url}/acp"
    with pytest.raises(TypeError, match="merchant:"):  # the token is for one merchant: name it
        provo.pay(url, rails=rails, options=provo.acp(cart=FARE), **block("a0"))
    assert stub.seen == [] and tokens.issued == []  # refused before anything was sent
    p = provo.pay(url, rails=rails, options=provo.acp(cart=FARE, merchant=SELLER), **block("a1"))
    assert p.receipt is not None
    assert p.receipt.status == "settled" and stub.shop.completes == 1
    (issued,) = tokens.issued
    assert issued["fields"]["seller_details[network_business_profile]"] == SELLER
    assert issued["fields"]["usage_limits[max_amount]"] == "1000"
    ((_, _, shop_headers, completed),) = sent(stub, "/complete")
    assert "authorization" not in shop_headers  # the agent's Stripe key goes to Stripe only
    assert json.loads(completed)["payment_data"]["instrument"]["credential"]["token"] == tokens.minted[0]


def test_your_credential_step_and_your_auth_with_the_config_s_clients(stub, tokens):
    """credential= still wins over the config's, through the client the config made (rails.ucp); auth= signs every
    request the rail's clients send, sync and async (the receipt records the signature's key id)."""

    class Signed(httpx.Auth):
        def auth_flow(self, request):
            request.headers["Signature-Input"] = 'sig1=("@method" "@path");keyid="agent-2026";tag="ucp"'
            request.headers["Signature"] = "sig1=:c2ln:"
            yield request

    rails = provo.setup(config(stub, tokens), policy=NO_POLICY, signer=SIGNER, auth={"ucp": Signed()})
    url = f"{stub.url}/ucp"
    mine = ucp.tokenize(present(rails.ucp), f"{stub.url}/tokenizer/ucp/tokenize", limit=600)
    p = provo.pay(url, rails=rails, options=provo.ucp(cart=room(), credential=mine), **block("s1"))
    later = asyncio.run(provo.apay(url, rails=rails, options=provo.ucp(cart=room()), **block("s2")))
    again = asyncio.run(
        provo.apay(url, rails=rails, options=provo.ucp(cart=room()), **block("s3"))
    )  # another event loop
    assert p.receipt is not None
    assert later.receipt is not None
    assert again.receipt is not None
    assert [p.receipt.status, later.receipt.status, again.receipt.status] == ["settled", "settled", "settled"]
    assert p.receipt.to_dict()["intent"]["maxMoney"] == {"amount": "6", "currency": "USD"}  # your step's cap
    for done in (p, later, again):
        assert done.receipt is not None
        assert done.receipt.to_dict()["railDetail"]["signatureKeyId"] == "agent-2026"
    ucp_calls = [h for _, path, h, _ in sent(stub, "") if path.startswith(("/ucp/", "/tokenizer/"))]
    assert len(ucp_calls) == 7 and all(h["signature-input"].endswith('tag="ucp"') for h in ucp_calls)
    assert len(tokens.issued) == 2  # the config's step, for the two apay calls: at Stripe's API, not signed


@pytest.mark.parametrize("rail", ["acp", "ucp"])
def test_a_checkout_rail_needs_httpx_and_setup_says_what_to_install(rail, monkeypatch):
    monkeypatch.setitem(sys.modules, "httpx", None)  # its import fails, as without it
    with pytest.raises(ImportError, match=rf'^{rail} needs httpx: pip install "httpx>=0.28"$'):
        provo.setup({"agent": {"name": "a"}, rail: {}}, policy=NO_POLICY, signer=SIGNER)


def test_a_config_s_stripe_tokens_need_stripe_s_sdk_and_setup_says_so_at_once(tokens, monkeypatch):
    """The config's token step (stripe.shared_payment_tokens) issues each token through stripe-python: without it,
    setup() raises ImportError, saying what to install, before any rail is made. Catches a missing SDK found only
    once a checkout is being paid."""
    stub = RailsStub(total=1000)
    monkeypatch.setitem(sys.modules, "stripe", None)  # its import fails, as without it
    try:
        with pytest.raises(
            ImportError,
            match=r'^stripe\.shared_payment_tokens needs Stripe\'s SDK: pip install "stripe==\d+\.\d+\.\d+"$',
        ):
            provo.setup(config(stub, tokens), policy=NO_POLICY, signer=SIGNER)
    finally:
        stub.close()
        stub.server.server_close()
    assert tokens.issued == []


def test_apay_makes_the_checkout_s_client_for_each_call_and_closes_it(tokens):
    """httpx's async clients belong to one event loop: apay makes the checkout's for each call, so each asyncio.run of
    a sync app pays, and closes it when the call ends. Against a business that keeps connections open for the next
    request, as a real one does: a client left open leaves its connections to the garbage collector, which warns."""
    stub = RailsStub(total=1000, keep_alive=True)
    rails = provo.setup(config(stub, tokens), policy=NO_POLICY, signer=SIGNER)
    gc.collect()  # what earlier tests left is collected first
    try:
        with warnings.catch_warnings(record=True) as left_open:
            warnings.simplefilter("always", ResourceWarning)
            for key in ("e1", "e2"):
                paying = provo.apay(f"{stub.url}/ucp", rails=rails, options=provo.ucp(cart=room()), **block(key))
                assert present(asyncio.run(paying).receipt).status == "settled"
            q = asyncio.run(provo.aquote(f"{stub.url}/acp", rails=rails, options=provo.acp(cart=FARE)))
            gc.collect()
    finally:
        stub.close()
        stub.server.server_close()
    assert q.status.value == "offered"
    assert [str(w.message) for w in left_open if issubclass(w.category, ResourceWarning)] == []


def agent_policy():
    return policy(policy_id="agent", max_per_tx={"USD": "100"})


def under_ap2():
    """What pays a checkout under UCP's AP2 extension, the only way a business signs its checkouts, beside your policy
    (agent_policy(), given to setup()): the user's mandate (the stand-in bank's, for the stand-in business,
    fare-shop), and a credential step that asks the user's credential provider, which checks the payment mandate
    before it issues the token that carries it."""
    from support.ap2_bank import AGENT, BANK, budget, issue
    from support.ucp_ap2 import CREDENTIAL_PROVIDER, CredentialProvider, checkout_mandate

    from linkhash.provo.mandates.ap2 import mandate

    return {
        "mandates": mandate(
            issue(budget(1000)), issuer_key=BANK, agent_key=AGENT, checkout_mandate=checkout_mandate("fare-shop")
        ),
        "options": provo.ucp(cart=room(), credential=CredentialProvider(), credential_provider=CREDENTIAL_PROVIDER),
    }


def test_the_business_s_keys_from_the_config_or_a_function(stub, tokens, tmp_path):
    """ucp.business_public_keys (a JSON file: the business's keys[]) checks its signed checkouts, which it signs under
    UCP's AP2 extension (your platform's profile lists it too); business_public_keys= a function in its place, read
    once for each payment: another key, and the checkout isn't completed."""
    pytest.importorskip("ap2", reason="install with: uv run --group ap2 ...")
    from support.ap2_bank import BANK
    from support.guide_stand_ins import AP2_PROFILES

    stub.business.bank = BANK  # its payment processor checks the payment mandate against the bank that issued it
    keys = stub.business.profile()["keys"]
    (tmp_path / "shop-keys.json").write_text(json.dumps({"keys": keys}))  # a JWK set, as the profile has it
    pinned = config(stub, tokens)
    pinned["ucp"]["platform_profile_url"] = AP2_PROFILES[0]  # a profile that lists AP2: the business signs
    pinned["ucp"]["business_public_keys"] = str(tmp_path / "shop-keys.json")
    url = f"{stub.url}/ucp"
    p = provo.pay(url, rails=provo.setup(pinned, policy=agent_policy(), signer=SIGNER), **under_ap2(), **block("k1"))
    assert p.receipt is not None
    assert p.receipt.status == "settled" and p.receipt.to_dict()["railDetail"]["merchantAuthorizationVerified"] is True
    now, calls = {"keys": keys}, []

    def business_keys(url):  # given the checkout's URL: one config, each business checked against its own keys
        calls.append(url)
        return now["keys"]

    plain = config(stub, tokens)
    plain["ucp"]["platform_profile_url"] = AP2_PROFILES[0]
    rails = provo.setup(plain, policy=agent_policy(), signer=SIGNER, business_public_keys=business_keys)
    good = provo.pay(url, rails=rails, **under_ap2(), **block("k2"))
    now["keys"] = [{**keys[0], "x": keys[0]["y"]}]  # not the business's key
    bad = provo.pay(url, rails=rails, **under_ap2(), **block("k3"))
    assert good.receipt is not None
    assert good.receipt.status == "settled" and good.receipt.to_dict()["railDetail"]["merchantAuthorizationVerified"]
    assert bad.receipt is not None
    assert bad.receipt.status == "failed" and isinstance(bad.error, ucp.MerchantAuthorizationInvalid)
    assert stub.business.completes == 2 and len(calls) == 2  # once each payment; the bad one was never completed
    assert all(u.startswith(f"{url}/checkout-sessions/") for u in calls) and not stub.business.refused
    with pytest.raises(ValueError, match="one or the other"):
        provo.setup(pinned, policy=NO_POLICY, signer=SIGNER, business_public_keys=business_keys)


def test_a_business_found_at_run_time_gets_a_rail_made_then(stub, tokens):
    """The rails you set up say which sites take UCP checkouts (discover reads each one's own profile); the one the
    user picks gets a rail made at run time, from a config built from its profile, with the same receipt key; and a
    policy that names only the businesses you set up refuses it, before anything is signed. A plain platform: the
    business signs nothing, so no keys are given (they're for UCP's AP2 extension)."""
    found = RailsStub(total=500)  # another business, at another origin
    try:
        rails = provo.setup(config(stub, tokens), policy=NO_POLICY, signer=SIGNER)
        offers = provo.discover(found.url, rails=rails)
        assert [(o.rail, o.evidence, o.client is rails) for o in offers] == [
            ("ucp", "profile", True),
            ("acp", "caller", True),
        ]
        assert offers[0].detail == {
            "transport": "rest",
            "endpoint": f"{found.url}/ucp",
            "handlers": ["stripe_payments", "wallet"],
        }
        profile = httpx.get(f"{found.url}/.well-known/ucp").json()
        assert profile["keys"]  # its signing keys, for when your profile lists AP2 too
        made_then = {"agent": {"name": rails.agent_name}, "ucp": {"platform_profile_url": PROFILE}}
        known = provo.policy(policy_id="known", merchant_allowlist=[stub.url])
        theirs = provo.setup(made_then, policy=known, signer=rails.signer)
        shop = present(theirs.ucp)
        theirs_token = ucp.tokenize(shop, f"{found.url}/ucp/tokenize")  # its handler's tokenizer: your step
        with pytest.raises(PolicyBlocked, match="merchant_not_in_allowlist") as refused:
            provo.pay(
                offers[0].detail["endpoint"],
                rails=theirs,
                options=provo.ucp(cart=room(), credential=theirs_token),
                **block("f1"),
            )
        assert refused.value.payment is not None
        assert refused.value.payment.receipt is not None
        assert refused.value.payment.receipt.status == "policy_blocked" and found.business.completes == 0
        chosen = provo.policy(policy_id="chosen", merchant_allowlist=[stub.url, found.url])
        theirs = provo.setup(made_then, policy=chosen, signer=rails.signer)  # set up again, under the policy chosen
        theirs_token = ucp.tokenize(present(theirs.ucp), f"{found.url}/ucp/tokenize")
        p = provo.pay(
            offers[0].detail["endpoint"],
            rails=theirs,
            options=provo.ucp(cart=room(), credential=theirs_token),
            **block("f2"),
        )
        assert p.receipt is not None
        r = p.receipt.to_dict()
        assert r["outcome"]["status"] == "settled" and r["railDetail"]["merchantAuthorizationVerified"] is None
        assert r["agent"]["keyFingerprint"] == SIGNER.fingerprint and found.business.completes == 1
        with pytest.raises(ValueError, match="JWKs"):
            provo.setup(
                {"agent": {"name": "a"}, "ucp": {"business_public_keys": [{"x": "1"}]}}, policy=NO_POLICY, signer=SIGNER
            )
    finally:
        found.close()


def test_checkouts_at_once_through_one_config(stub, tokens):
    """Three UCP checkouts at once from threads, through the one client setup() kept, under a budget that fits two:
    the stand-in holds each complete until two are in flight, so the third is decided, at its token, while both are
    held, and refused. Then two at once through apay, in one event loop, each with the client it made: if they took
    turns, the stand-in would wait for the second in vain."""
    limits = policy(policy_id="trip", budget={"USD": "20"}, receipts=[])
    rails = provo.setup(config(stub, tokens), policy=limits, signer=SIGNER)
    url, business = f"{stub.url}/ucp", stub.business
    stub.business = Held(business, 2)
    start, done = threading.Barrier(3, timeout=10), {}

    def one(key):
        start.wait()
        try:
            done[key] = provo.pay(url, rails=rails, options=provo.ucp(cart=room()), **block(key))
        except PolicyBlocked as e:
            done[key] = e.payment

    threads = [threading.Thread(target=one, args=(f"t{i}",)) for i in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert sorted(p.receipt.status for p in done.values()) == ["policy_blocked", "settled", "settled"]
    assert limits.spent == {"USD": "20"} and limits.held == {} and business.completes == 2
    assert sorted(p.receipt.to_dict()["idempotencyKey"] for p in done.values()) == ["t0", "t1", "t2"]
    stub.business = Held(business, 2)
    rails = provo.setup(config(stub, tokens), policy=NO_POLICY, signer=SIGNER)  # the budget is spent: rails with none

    async def both():
        return await asyncio.gather(
            *(provo.apay(url, rails=rails, options=provo.ucp(cart=room()), **block(f"g{i}")) for i in range(2))
        )

    together = asyncio.run(both())
    assert [present(p.receipt).status for p in together] == ["settled", "settled"] and business.completes == 4


def test_cards_from_the_config_pay_through_the_issuer_whose_card_it_is(issuers, monkeypatch, tmp_path):
    """Catches the config's key not reaching its issuer, or the clients not made from the provider's base_url."""
    issuing, fake = FakeIssuing(), FakeLithic()
    at_stripe, at_lithic = issuers(stripe_server(issuing)), issuers(lithic_server(fake))
    monkeypatch.setenv("STRIPE_KEY", "rk_test_reads")
    (tmp_path / "lithic.key").write_text("lithic-sandbox-key\n")
    providers = {  # the card rail's issuers: Stripe Issuing (stripe.issuing, read-only) and Lithic
        "stripe": {"secret_key": {"env": "STRIPE_KEY"}, "base_url": at_stripe.url, "issuing": {}},
        "lithic": {"api_key": str(tmp_path / "lithic.key"), "environment": "sandbox", "base_url": at_lithic.url},
        "card": {"max_amount_per_payment": {"USD": "2000"}},  # the rail's cap: over Provo's default of 100
    }
    rails = provo.setup({"agent": {"name": "trip-agent"}, **providers}, policy=NO_POLICY, signer=SIGNER)
    stripe_card, lithic_card = issuing.own_card(120000), fake.own_card(limit_minor=2000)

    def at_the_hotel(token):  # the merchant charges the Lithic card: authorized, then cleared
        t = fake.transactions.simulate_authorization(amount=1000, descriptor="Hotel", pan=lithic_card.pan)
        fake.transactions.simulate_clearing(token=t.token)

    air = provo.pay(
        "https://air.example", rails=rails, options=provo.card(stripe_card, charge=issuing.charge), **block("c1")
    )
    hotel = provo.pay(
        "https://hotel.example", rails=rails, options=provo.card(lithic_card.token, charge=at_the_hotel), **block("c2")
    )
    assert air.receipt is not None
    assert hotel.receipt is not None
    assert [air.receipt.status, hotel.receipt.status] == ["settled", "settled"]
    assert [present(p.receipt).to_dict()["railDetail"]["issuer"] for p in (air, hotel)] == ["stripe", "lithic"]
    assert {auth for *_, auth in at_stripe.seen} == {"Bearer rk_test_reads"}  # the config's key, at its base_url
    assert {auth for *_, auth in at_lithic.seen} == {"lithic-sandbox-key"}
    assert air.receipt.to_dict()["agent"]["name"] == "trip-agent" and issuing.writes == fake.writes == 0  # read-only
    q = provo.quote("https://air.example", rails=rails, options=provo.card(stripe_card, charge=issuing.charge))
    assert q.status.value == "unsupported" and q.payable  # a card can't ask a price: its limit is the ceiling
    with pytest.raises(ValueError, match="not a card of any issuer"):
        provo.pay("https://air.example", rails=rails, options=provo.card("card_123", charge=print), **block("c3"))
    with pytest.raises(ValueError, match="say which issuer"):  # neither may issue cards
        provo.pay(
            "https://air.example", rails=rails, options=provo.card(charge=print, limit=Money("5", "USD")), **block("c4")
        )
    with pytest.raises(TypeError, match="options: name what you may pay with"):  # these rails pay no URL (x402, MPP)
        provo.pay("https://air.example", rails=rails, **block("c5"))
    assert rails.list_rails()[4] == {
        "rail": "card",
        "status": "configured",
        "networks": [],
        "issuers": ["stripe", "lithic"],
    }
    assert list(rails.cards) == ["stripe", "lithic"] and rails.ucp is None and rails.acp is None


def test_a_card_payment_stopped_by_ctrl_c_has_its_receipt_kept_in_the_store(issuers, monkeypatch):
    """pay(store=…) on its own path (a card): Ctrl-C while the merchant is charging leaves the block's receipt kept in
    the store, and the KeyboardInterrupt is what the caller gets, also when the store fails. Catches receipts that
    only a returned or failed call would keep, one left unsigned as the chain moved under it, and a store's error raised
    in place of the interrupt."""
    from support.receipt_store import MemoryStore

    issuing = FakeIssuing()
    at_stripe = issuers(stripe_server(issuing))
    monkeypatch.setenv("STRIPE_KEY", "rk_test_reads")
    providers = {
        "stripe": {"secret_key": {"env": "STRIPE_KEY"}, "base_url": at_stripe.url, "issuing": {}},
        "card": {"max_amount_per_payment": {"USD": "2000"}},
    }
    rails = provo.setup({"agent": {"name": "trip-agent"}, **providers}, policy=NO_POLICY, signer=SIGNER)
    card = issuing.own_card(120000)

    def interrupted(token):
        raise KeyboardInterrupt

    class Broken(MemoryStore):
        def append(self, link):
            raise OSError("the database is down")

    store, moved = MemoryStore(), MemoryStore(moves=1)
    for kept_in in (store, moved, Broken()):
        with pytest.raises(KeyboardInterrupt):
            provo.pay(
                "https://air.example",
                rails=rails,
                options=provo.card(card, charge=interrupted),
                idempotency_key="c1",
                store=kept_in,
            )
    [kept] = store.kept()
    assert kept["idempotencyKey"] == "c1" and kept["outcome"]["status"] != "settled"
    assert verify(store.kept(), [SIGNER.public_key()]).ok
    [linked] = moved.kept()  # after the other payment's receipt that got there first, and signed again
    assert linked["prevReceiptHash"] == moved.chain[0]["receiptHash"]
    assert verify_signature(SIGNER.public_key(), linked["receiptHash"].encode(), linked["signature"])


def test_a_card_issued_for_the_purchase_by_the_one_issuer_that_issues(issuers, monkeypatch):
    issuing = FakeIssuing()
    at_stripe, at_lithic = issuers(stripe_server(issuing)), issuers(lithic_server(FakeLithic()))
    monkeypatch.setenv("STRIPE_KEY", "sk_test_writes")
    providers = {
        "stripe": {
            "secret_key": {"env": "STRIPE_KEY"},
            "base_url": at_stripe.url,
            "issuing": {"can_issue_cards": True, "cardholder_id": "ich_test1"},
        },
        # it may only read
        "lithic": {"api_key": {"env": "STRIPE_KEY"}, "environment": "sandbox", "base_url": at_lithic.url},
    }
    rails = provo.setup({"agent": {"name": "trip-agent"}, **providers}, policy=NO_POLICY, signer=SIGNER)
    handed = []

    def charge(card):
        handed.append(card)
        issuing.charge(card.id)

    p = provo.pay(
        "https://air.example", rails=rails, options=provo.card(charge=charge, limit=Money("12", "USD")), **block("i1")
    )
    assert p.receipt is not None
    assert p.receipt.status == "settled" and issuing.creates == 1 and handed[0].id.startswith("ic_")


@pytest.mark.parametrize(
    "more, env, error",
    [
        (
            {"ucp": {"platform_profile_url": "agent.example"}},
            {},
            r"ucp\.platform_profile_url: got 'agent\.example': your platform's UCP profile",
        ),
        (
            {"ucp": {"finality_by_handler": {"crypto": "final"}}},
            {},
            r"ucp\.finality_by_handler\.crypto: one of irreversible",
        ),
        ({"ucp": {"bogus": 1}}, {}, r"ucp: unknown bogus"),
        ({"ucp": {"tokenizer": {"url": "https://t.example"}}}, {}, r"ucp: unknown tokenizer"),  # your step, in code
        ({"acp": {"psp": {"url": "https://psp.example"}}}, {}, r"acp: unknown psp"),  # your step, in code
        ({"acp": {"timeout_seconds": -1}}, {}, r"acp\.timeout_seconds"),
        ({"ucp": {"max_amount_per_payment": "100"}}, {}, r"ucp\.max_amount_per_payment: \{currency: amount\}"),
        (
            {"acp": {"max_amount_per_payment": {"USD": 100}}},
            {},
            r"acp\.max_amount_per_payment\.USD: got 100: an amount, as a string",
        ),
        ({"card": {}}, {}, r"card: the card rail pays through an issuer: add stripe\.issuing or lithic"),
        ({"card": {"stripe": {}}}, {}, r"card: unknown stripe"),
        ({"stripe": {}}, {}, r"stripe\.secret_key"),
        ({"stripe": {"secret_key": {"env": "K"}}}, {"K": "pk_test_abc"}, "a Stripe secret or restricted key"),
        (
            {"stripe": {"secret_key": {"env": "K"}, "issuing": {"can_issue_cards": True, "cardholder_id": "bob"}}},
            {"K": "sk_test_1"},
            r"stripe\.issuing\.cardholder_id: a Stripe id",
        ),
        (
            {"stripe": {"secret_key": {"env": "K"}, "issuing": {"can_issue_cards": True}}},
            {"K": "sk_test_1"},
            r"stripe\.issuing\.cardholder_id: the cardholder issued cards go to",
        ),
        (
            {"stripe": {"secret_key": {"env": "K"}, "issuing": {"cardholder_id": "ich_1"}}},
            {"K": "sk_test_1"},
            r"stripe\.issuing\.cardholder_id: set can_issue_cards: true too",
        ),
        (
            {"stripe": {"secret_key": {"env": "K"}, "issuing": {"financial_account_id": "fa_1"}}},
            {"K": "sk_test_1"},
            r"stripe\.issuing\.financial_account_id: set can_issue_cards: true too",
        ),
        (
            {"stripe": {"secret_key": {"env": "K"}, "issuing": {"can_issue_cards": "yes"}}},
            {"K": "sk_test_1"},
            r"stripe\.issuing\.can_issue_cards: true lets",
        ),
        (
            {"stripe": {"secret_key": {"env": "K"}, "shared_payment_tokens": {}}},
            {"K": "sk_test_1"},
            r"stripe\.shared_payment_tokens\.payment_method_id",
        ),
        (
            {"lithic": {"api_key": {"env": "K"}, "environment": "sandbox", "account_token": "acct-1"}},
            {"K": "lithic_key_1"},
            r"lithic\.account_token: set can_issue_cards: true too",
        ),
        (
            {"lithic": {"api_key": {"env": "K"}}},
            {"K": "lithic_key_1"},
            r'lithic\.environment: "sandbox" or "production"',
        ),
    ],
)
def test_what_the_checkout_and_card_sections_refuse(more, env, error, monkeypatch):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=error) as refused:
        provo.setup({"agent": {"name": "a"}, **more}, policy=NO_POLICY, signer=SIGNER)
    assert not any(value in str(refused.value) for value in env.values())  # never what it read


def test_what_setup_s_own_pieces_refuse():
    base = {"agent": {"name": "a"}, "ucp": {}}
    with pytest.raises(ValueError, match=r"auth: acp: the config sets up no acp"):
        provo.setup(base, policy=NO_POLICY, signer=SIGNER, auth={"acp": httpx.BasicAuth("u", "p")})
    with pytest.raises(TypeError, match="auth: ucp: an httpx.Auth"):
        provo.setup(base, policy=NO_POLICY, signer=SIGNER, auth={"ucp": ("u", "p")})  # pyright: ignore[reportArgumentType]
    with pytest.raises(ValueError, match=r"sets up no ucp"):
        provo.setup({"agent": {"name": "a"}, "acp": {}}, policy=NO_POLICY, signer=SIGNER, business_public_keys=list)  # pyright: ignore[reportArgumentType]
    with pytest.raises(TypeError, match="a function"):
        provo.setup(base, policy=NO_POLICY, signer=SIGNER, business_public_keys=[{"kty": "EC"}])  # pyright: ignore[reportArgumentType]
    rails = provo.setup(
        base, policy=NO_POLICY, signer=SIGNER
    )  # a UCP client and nothing else: your own credential step
    with pytest.raises(TypeError, match=r"credential: .*stripe\.shared_payment_tokens"):
        provo.pay("https://shop.example/ucp", rails=rails, options=provo.ucp(cart=room()), **block("k"))
    assert repr(rails) == "Rails(agent='a', rails=['ucp'])"


def test_a_live_stripe_key_is_said_on_the_log_never_shown(monkeypatch, caplog):
    import logging

    key = "sk_live_" + "x" * 24
    monkeypatch.setenv("STRIPE_LIVE_ONE", key)
    with caplog.at_level(logging.WARNING, logger="linkhash.provo"):
        provo.setup(
            {"agent": {"name": "a"}, "stripe": {"secret_key": {"env": "STRIPE_LIVE_ONE"}, "issuing": {}}},
            policy=NO_POLICY,
            signer=LocalSigner(bytes(32)),
        )
    assert "stripe.secret_key is a live Stripe key: these rails move real money" in caplog.text
    assert key not in caplog.text


@pytest.fixture
def dear():
    """The stand-in's checkouts at 200.00 USD each: over Provo's default cap of 100 per payment."""
    s = RailsStub(total=20000)
    yield s
    s.close()
    s.server.server_close()


@pytest.mark.parametrize("rail", ["acp", "ucp"])
def test_a_config_s_max_amount_per_payment_false_is_no_cap(dear, tokens, rail):
    """Catches `false` read as no setting (Provo's default cap of 100 then refusing the 200 USD checkout), or as a
    cap of nothing."""
    options = provo.acp(cart=FARE, merchant=SELLER) if rail == "acp" else provo.ucp(cart=room())
    capped = provo.setup(config(dear, tokens), policy=NO_POLICY, signer=SIGNER)
    with pytest.raises(PolicyBlocked, match="over .*max_amount_per_payment: 200 USD, more than its 100"):
        provo.pay(f"{dear.url}/{rail}", rails=capped, options=options, **block(f"{rail}-capped"))
    section = {"max_amount_per_payment": False, **({"platform_profile_url": PROFILE} if rail == "ucp" else {})}
    uncapped = provo.setup(config(dear, tokens, **{rail: section}), policy=NO_POLICY, signer=SIGNER)
    p = provo.pay(f"{dear.url}/{rail}", rails=uncapped, options=options, **block(f"{rail}-uncapped"))
    assert p.receipt is not None and p.receipt.status == "settled"


@pytest.mark.parametrize(("default", "settled"), [("150", False), ("250", True)])
def test_a_config_s_default_cap_holds_any_currency_it_doesn_t_name(dear, tokens, caplog, default, settled):
    """{"EUR": "1", "default": …}: a USD checkout is held to the default, and the log says the default was used for
    USD. Catches the default dropped (Provo's 100 refusing both), or a currency it doesn't name refused outright."""
    caps = {"max_amount_per_payment": {"EUR": "1", "default": default}}
    rails = provo.setup(config(dear, tokens, acp=caps), policy=NO_POLICY, signer=SIGNER)
    pay = provo.acp(cart=FARE, merchant=SELLER)
    with caplog.at_level("INFO", logger="linkhash.provo"):
        if settled:
            p = provo.pay(f"{dear.url}/acp", rails=rails, options=pay, **block("a-default"))
            assert p.receipt is not None and p.receipt.status == "settled"
        else:
            with pytest.raises(PolicyBlocked, match=f"200 USD, more than its {default}"):
                provo.pay(f"{dear.url}/acp", rails=rails, options=pay, **block("a-default"))
    assert any("USD" in r.getMessage() and "default" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize(("cap", "settled"), [(False, True), ({"default": "150"}, True), ({"default": "50"}, False)])
def test_a_config_s_card_cap_false_or_default_holds_a_purchase_as_said(issuers, monkeypatch, cap, settled):
    """A card bought for 120 USD: over Provo's default cap of 100, so it pays only with no cap (false) or a default
    above it. Catches the card section's false or default read as no setting."""
    issuing = FakeIssuing()
    at_stripe = issuers(stripe_server(issuing))
    monkeypatch.setenv("STRIPE_KEY", "sk_test_writes")
    providers = {
        "stripe": {
            "secret_key": {"env": "STRIPE_KEY"},
            "base_url": at_stripe.url,
            "issuing": {"can_issue_cards": True, "cardholder_id": "ich_test1"},
        },
        "card": {"max_amount_per_payment": cap},
    }
    rails = provo.setup({"agent": {"name": "trip-agent"}, **providers}, policy=NO_POLICY, signer=SIGNER)
    bought = provo.card(charge=lambda card: issuing.charge(card.id), limit=Money("120", "USD"))
    if settled:
        p = provo.pay("https://air.example", rails=rails, options=bought, **block("c-cap"))
        assert p.receipt is not None and p.receipt.status == "settled"
    else:
        with pytest.raises(PolicyBlocked, match="120 USD, more than its 50"):
            provo.pay("https://air.example", rails=rails, options=bought, **block("c-cap"))
        assert issuing.creates == 0


@needs("ucp_sdk")
def test_a_handler_s_finality_from_the_config_is_the_receipt_s(stub, tokens):
    """Catches ucp.finality_by_handler dropped: a payment that can't be reversed recorded as reversible."""
    cfg = config(stub, tokens)
    cfg["ucp"]["finality_by_handler"] = {"stripe_payments": "irreversible"}
    rails = provo.setup(cfg, policy=NO_POLICY, signer=SIGNER)
    p = provo.pay(f"{stub.url}/ucp", rails=rails, options=provo.ucp(cart=room()), **block("f1"))
    assert present(p.receipt).to_dict()["outcome"]["finalityClass"] == "irreversible"


@pytest.fixture
def proxy(monkeypatch):
    """An HTTPS proxy on this machine that refuses every tunnel, for the SDKs' clients to go through: the hosts they
    asked it for, so a test sees which one a client calls and nothing leaves this machine."""
    asked: list[str] = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_CONNECT(self):
            asked.append(self.path)
            self.send_response(502)
            self.send_header("Content-Length", "0")
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    for name in ("NO_PROXY", "no_proxy", "ALL_PROXY", "all_proxy", "https_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{server.server_port}")
    yield asked
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize(
    ("environment", "host"), [("sandbox", "sandbox.lithic.com:443"), ("production", "api.lithic.com:443")]
)
def test_lithic_is_asked_in_the_config_s_environment(proxy, monkeypatch, slept, environment, host):
    """Catches lithic.environment dropped: a sandbox config that sends its key, and its purchases, to production."""
    monkeypatch.setenv("LITHIC_KEY", "lithic-key")
    providers = {"lithic": {"api_key": {"env": "LITHIC_KEY"}, "environment": environment}}
    rails = provo.setup({"agent": {"name": "trip-agent"}, **providers}, policy=NO_POLICY, signer=SIGNER)
    card = provo.card("0f6c1d2e-3a4b-4c5d-8e9f-a0b1c2d3e4f5", charge=print)
    with pytest.raises(lithic.APIConnectionError):
        provo.pay("https://hotel.example", rails=rails, options=card, **block("env"))
    assert set(proxy) == {host}
