"""Stripe's shared payment tokens as a checkout's credential: ucp.issue_shared_payment_token and
acp.issue_shared_payment_token issue one from the agent's Stripe account for each checkout, when it's paid, after the
policies the client was attached with decide its limit (the checkout's total), and to the business's Stripe profile
(UCP: the one its checkout's Stripe handler names; ACP: merchant=). From a config too
(stripe.shared_payment_tokens). Offline: in-memory checkouts and a local stand-in for Stripe's token API."""

import asyncio
import gc
import json
import math
import sys
import time
import warnings
from datetime import UTC, datetime

import pytest

httpx = pytest.importorskip("httpx", reason="install with: uv run --group rails ...")
stripe_sdk = pytest.importorskip("stripe", reason="install with: uv run --group rails ...")  # issues the tokens

from support.acp_merchant import BASE as ACP  # noqa: E402
from support.acp_merchant import Merchant  # noqa: E402
from support.clock import clear_of_the_minute_s_end  # noqa: E402
from support.guide_stand_ins import RailsStub  # noqa: E402
from support.sdks import needs  # noqa: E402
from support.stripe_tokens import HANDLER, SELLER, StripeTokens  # noqa: E402
from support.ucp_business import BASE as UCP  # noqa: E402
from support.ucp_business import Business, instrument  # noqa: E402
from support.values import present  # noqa: E402

from linkhash import provo  # noqa: E402
from linkhash.provo import NO_POLICY, LocalSigner, PolicyBlocked, policy  # noqa: E402
from linkhash.provo._internal import _spt  # noqa: E402  (the token's expiry at a given time: the clock isn't faked)
from linkhash.provo.rails import acp, ucp  # noqa: E402

SIGNER = LocalSigner(bytes(range(32)))
KEY, CARD = "sk_test_agent", "pm_card_visa"


@pytest.fixture
def stripe():
    s = StripeTokens()
    yield s
    s.close()


def attached(rail, route, *, sync=True, policy=NO_POLICY):
    kind = httpx.Client if sync else httpx.AsyncClient
    http = kind(transport=httpx.MockTransport(route), headers={"UCP-Agent": 'profile="https://agent.example/p"'})
    return (ucp if rail == "ucp" else acp).attach(SIGNER, http, policy=policy)


def block(key):
    return {"agent_name": "trip-agent", "idempotency_key": key, "prev_hash": None}


def cart():
    return {"line_items": [{"item": {"id": "fares"}, "quantity": 1}], "payment": instrument()}


def iso(seconds: int) -> str:
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def budget(usd: str):
    return policy(policy_id="trip", budget={"USD": usd}, receipts=[])


@needs("ucp_sdk")
def test_a_ucp_checkout_paid_with_a_token_issued_for_it(stripe):
    b = Business()  # 899 USD
    b.handlers = {"com.stripe.payments": [HANDLER]}  # its checkouts name its Stripe profile
    shop = attached("ucp", b, policy=budget("1000"))
    issue = ucp.issue_shared_payment_token(shop, base_url=stripe.url, key=KEY, payment_method=CARD)
    before = time.time()
    p = provo.pay(UCP, rails=[shop], options=provo.ucp(cart=cart(), credential=issue), **block("k1"))
    after = time.time()
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert r["outcome"]["status"] == "settled" and r["intent"]["maxMoney"] == {"amount": "899", "currency": "USD"}
    assert b.seen_payments[0]["instruments"][0]["credential"] == {"type": "stripe_payment_token", "token": "spt_test_1"}
    (asked,) = stripe.issued
    assert asked["fields"] == {
        "payment_method": CARD,
        "seller_details[network_business_profile]": SELLER,  # from the checkout's Stripe handler
        "usage_limits[currency]": "usd",
        "usage_limits[max_amount]": "89900",  # its total, in cents
        "usage_limits[expires_at]": asked["fields"]["usage_limits[expires_at]"],
        "shared_metadata[ucp_checkout]": "chk_1",
    }
    assert asked["version"] == "2026-09-30.preview" and asked["auth"] == f"Bearer {KEY}"  # the agent's own key
    expires = int(asked["fields"]["usage_limits[expires_at]"])
    # 15 minutes unless you say, rounded up to the next whole minute (a retry within it is the same request)
    assert math.ceil((before + 900) / 60) * 60 <= expires <= math.ceil((after + 900) / 60) * 60
    assert asked["idempotency"].startswith("provo-spt:") and asked["idempotency"].endswith(":k1")  # the payment's key
    assert r["railDetail"]["tokenExpiresAt"] == iso(expires)  # the receipt says when it expires, as Stripe was told

    tight = attached("ucp", b, policy=budget("100"))  # less than its total: refused before a token is issued
    issue = ucp.issue_shared_payment_token(tight, base_url=stripe.url, key=KEY, payment_method=CARD)
    with pytest.raises(PolicyBlocked):
        provo.pay(UCP, rails=[tight], options=provo.ucp(cart=cart(), credential=issue), **block("k2"))
    assert len(stripe.issued) == 1 and b.completes == 1

    async def over_async():  # the same, with an async client: the step is async too
        shop = attached("ucp", b, sync=False)
        step = ucp.issue_shared_payment_token(
            shop, base_url=stripe.url, key=KEY, payment_method=CARD, seller="profile_test_other"
        )
        return await provo.apay(UCP, rails=[shop], options=provo.ucp(cart=cart(), credential=step), **block("k3"))

    assert present(asyncio.run(over_async()).receipt).status == "settled"
    assert stripe.issued[-1]["fields"]["seller_details[network_business_profile]"] == "profile_test_other"
    assert stripe.issued[-1]["auth"] == f"Bearer {KEY}"


@needs("ucp_sdk")
def test_a_token_stripe_won_t_issue_and_a_checkout_that_names_no_profile(stripe):
    b = Business()
    shop = attached("ucp", b)
    issue = ucp.issue_shared_payment_token(shop, base_url=stripe.url, key=KEY, payment_method=CARD)
    with pytest.raises(ValueError, match="names none"):  # no Stripe handler in its checkout, no seller=
        provo.pay(UCP, rails=[shop], options=provo.ucp(cart=cart(), credential=issue), **block("k1"))
    b.handlers = {"com.stripe.payments": [HANDLER]}
    stripe.mode = "refuse"
    p = provo.pay(UCP, rails=[shop], options=provo.ucp(cart=cart(), credential=issue), **block("k2"))
    assert isinstance(p.error, stripe_sdk.InvalidRequestError) and "same as the counterparty" in str(p.error)
    assert b.completes == 0  # no token: complete wasn't sent
    with pytest.raises(TypeError, match="pm_"):
        ucp.issue_shared_payment_token(shop, base_url=stripe.url, key=KEY, payment_method="card_1")
    with pytest.raises(TypeError, match="sk_"):
        ucp.issue_shared_payment_token(shop, base_url=stripe.url, key="pk_test_x", payment_method=CARD)
    with pytest.raises(TypeError, match="base_url is Stripe's API, http"):
        ucp.issue_shared_payment_token(shop, base_url="stripe.example", key=KEY, payment_method=CARD)


@needs("ucp_sdk")
def test_a_stripe_token_pays_only_a_business_that_lists_stripe_s_handler(stripe):
    """UCP: a business's checkout lists the payment handlers it takes (ucp.payment_handlers). The business's choice
    comes first: a Stripe token is issued only where Stripe's handler (com.stripe.payments) is listed, or none is (then
    seller= names the profile), and to any other it's refused before anything is issued, seller= or not. Catches a
    token sent to a business that can't take it."""
    b = Business()
    b.handlers = {"com.google.pay": [{"id": "gpay", "version": "2026-08-25", "config": {}}]}
    shop = attached("ucp", b)
    issue = ucp.issue_shared_payment_token(shop, base_url=stripe.url, key=KEY, payment_method=CARD, seller=SELLER)
    with pytest.raises(provo.NoRailOffered, match=r"payment handlers are com\.google\.pay, not Stripe's"):
        provo.pay(UCP, rails=[shop], options=provo.ucp(cart=cart(), credential=issue), **block("k1"))
    not_taken = pytest.raises(provo.NotTaken, match=r"not Stripe's")  # the step alone says so (a ValueError)
    with not_taken, provo.payment(**block("k1")):
        issue(shop.post(f"{UCP}/checkout-sessions", json=cart()).json())
    assert stripe.issued == [] and b.completes == 0  # nothing issued, nothing sent
    b.handlers["com.stripe.payments"], b.state = [HANDLER], "ready_for_complete"  # Stripe's among them: it pays
    p = provo.pay(UCP, rails=[shop], options=provo.ucp(cart=cart(), credential=issue), **block("k2"))
    assert p.receipt is not None
    assert p.receipt.status == "settled" and len(stripe.issued) == 1


def test_an_acp_checkout_paid_with_a_token_issued_for_it(stripe):
    m, sent = Merchant(), []

    def route(request):
        if request.url.path.endswith("/complete"):
            sent.append(request.read())
        return m(request)

    m.handlers = ["adyen", "stripe"]
    shop = attached("acp", route, policy=budget("1000"))
    issue = acp.issue_shared_payment_token(shop, base_url=stripe.url, key=KEY, payment_method=CARD, merchant=SELLER)
    p = provo.pay(ACP, rails=[shop], options=provo.acp(cart={"items": []}, credential=issue), **block("k1"))
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert r["outcome"]["status"] == "settled" and r["intent"]["maxMoney"] == {"amount": "899", "currency": "USD"}
    assert r["railDetail"]["allowanceMaxMinor"] == 89900 and r["railDetail"]["allowanceMerchantId"] == SELLER
    paid_with = json.loads(sent[0])["payment_data"]
    assert paid_with["instrument"]["credential"] == {"type": "spt", "token": "spt_test_1"}  # as a delegated token's
    assert paid_with["handler_id"] == "stripe_card"  # ACP requires it: the session's handler that is Stripe's
    assert stripe.issued[0]["fields"]["seller_details[network_business_profile]"] == SELLER
    assert stripe.issued[0]["fields"]["shared_metadata[acp_checkout_session]"] == "cs_1"
    assert stripe.issued[0]["idempotency"].startswith("provo-spt:") and stripe.issued[0]["idempotency"].endswith(":k1")
    assert r["railDetail"]["allowanceExpiresAt"] == iso(int(stripe.issued[0]["fields"]["usage_limits[expires_at]"]))
    m.state = "ready_for_payment"  # a new session (this merchant keeps its last one's status)
    tight = attached("acp", route, policy=budget("100"))
    step = acp.issue_shared_payment_token(tight, base_url=stripe.url, key=KEY, payment_method=CARD, merchant=SELLER)
    with pytest.raises(PolicyBlocked):  # decided at its allowance, before Stripe is asked
        provo.pay(ACP, rails=[tight], options=provo.acp(cart={"items": []}, credential=step), **block("k2"))
    assert len(stripe.issued) == 1
    with pytest.raises(TypeError, match="merchant"):
        acp.issue_shared_payment_token(shop, base_url=stripe.url, key=KEY, payment_method=CARD, merchant="fare-shop")


def test_a_stripe_token_pays_only_a_merchant_whose_payment_provider_is_stripe(stripe):
    """ACP 2026-04-17: a merchant's checkout names its payment handlers, each with its payment provider (psp). The
    merchant's choice comes first: a Stripe token is issued only to a merchant whose provider is Stripe, or one that
    names none, and to any other it's refused before anything is issued. Catches a token sent to a merchant whose
    provider can't charge it."""
    m = Merchant()
    shop = attached("acp", m)
    issue = acp.issue_shared_payment_token(shop, base_url=stripe.url, key=KEY, payment_method=CARD, merchant=SELLER)
    m.handlers = ["adyen"]
    with pytest.raises(provo.NoRailOffered, match=r"the merchant's payment provider is adyen, not Stripe"):
        provo.pay(ACP, rails=[shop], options=provo.acp(cart={"items": []}, credential=issue), **block("k1"))
    assert stripe.issued == [] and m.completes == 0  # nothing issued, nothing sent
    m.handlers, m.state = ["adyen", "stripe"], "ready_for_payment"  # Stripe among them: it pays
    p = provo.pay(ACP, rails=[shop], options=provo.acp(cart={"items": []}, credential=issue), **block("k2"))
    assert p.receipt is not None
    assert p.receipt.status == "settled" and len(stripe.issued) == 1


@needs("ucp_sdk")
def test_a_config_s_stripe_step_issues_each_checkout_s_token(stripe, monkeypatch):
    """The agent's Stripe account (stripe), whose shared_payment_tokens both checkout rails pay with: what each token
    is issued with (the key, by reference, and the PaymentMethod), no token: pay(rails=rails) issues one for each
    checkout."""
    monkeypatch.setenv("AGENT_STRIPE", KEY)
    stub = RailsStub(total=1000, parts=("acp", "ucp", "tokens"))
    try:
        stub.business.handlers = {"com.stripe.payments": [HANDLER]}
        account = {
            "secret_key": {"env": "AGENT_STRIPE"},
            "base_url": stripe.url,
            "shared_payment_tokens": {"payment_method_id": CARD},
        }
        config = {"agent": {"name": "trip-agent"}, "stripe": account, "ucp": {}, "acp": {}}
        rails = provo.setup(config, policy=NO_POLICY, signer=SIGNER)
        room = {"line_items": [{"item": {"id": "fares"}, "quantity": 1}], "payment": instrument()}
        paid = provo.pay(
            f"{stub.url}/ucp", rails=rails, idempotency_key="u1", prev_hash=None, options=provo.ucp(cart=room)
        )
        fare = {"line_items": [{"id": "fares", "quantity": 1}]}
        acp_paid = provo.pay(
            f"{stub.url}/acp",
            rails=rails,
            idempotency_key="a1",
            prev_hash=None,
            options=provo.acp(cart=fare, merchant=SELLER),
        )
        assert paid.receipt is not None
        assert acp_paid.receipt is not None
        assert [paid.receipt.status, acp_paid.receipt.status] == ["settled", "settled"]
        assert [a["fields"]["usage_limits[max_amount]"] for a in stripe.issued] == ["1000", "1000"]
        with pytest.raises(TypeError, match="merchant"):  # ACP's token is for the merchant you name
            provo.pay(
                f"{stub.url}/acp", rails=rails, idempotency_key="a2", prev_hash=None, options=provo.acp(cart=fare)
            )
    finally:
        stub.close()


@needs("ucp_sdk")
def test_without_stripe_s_sdk_a_token_step_says_what_to_install_before_anything_is_sent(stripe, monkeypatch):
    """Each token is issued through stripe-python: without it, making UCP's or ACP's step raises ImportError, saying
    what to install, before anything is sent. Catches a missing SDK found only once a checkout is being paid."""
    monkeypatch.setitem(sys.modules, "stripe", None)  # its import fails, as without it
    with pytest.raises(
        ImportError, match=r'^ucp\.issue_shared_payment_token needs Stripe\'s SDK: pip install "stripe==\d+\.\d+\.\d+"$'
    ):
        ucp.issue_shared_payment_token(attached("ucp", Business()), base_url=stripe.url, key=KEY, payment_method=CARD)
    with pytest.raises(
        ImportError, match=r'^acp\.issue_shared_payment_token needs Stripe\'s SDK: pip install "stripe==\d+\.\d+\.\d+"$'
    ):
        acp.issue_shared_payment_token(
            attached("acp", Merchant()), base_url=stripe.url, key=KEY, payment_method=CARD, merchant=SELLER
        )
    assert stripe.issued == []


@needs("ucp_sdk")
def test_each_token_s_client_to_stripe_is_closed_once_it_s_issued(stripe):
    """Each token is issued through a client of its own (the agent's key, never the checkout's client), closed once
    the token is issued: Stripe keeps a connection open for the next request (the stand-in too), so a client left
    open leaves its connection to the garbage collector, which warns. Catches the sync step's client left open."""
    b = Business()
    b.handlers = {"com.stripe.payments": [HANDLER]}
    shop = attached("ucp", b, policy=budget("2000"))  # both checkouts (899 USD each) within it
    issue = ucp.issue_shared_payment_token(shop, base_url=stripe.url, key=KEY, payment_method=CARD)
    gc.collect()  # what earlier tests left is collected first
    with warnings.catch_warnings(record=True) as left_open:
        warnings.simplefilter("always", ResourceWarning)
        for key in ("k1", "k2"):
            options = provo.ucp(cart=cart(), credential=issue)
            assert provo.pay(UCP, rails=[shop], options=options, **block(key)).ok
        gc.collect()
    assert len(stripe.minted) == 2
    assert [str(w.message) for w in left_open if issubclass(w.category, ResourceWarning)] == []


@needs("ucp_sdk")
@pytest.mark.parametrize("sync", [True, False], ids=["pay", "apay"])
def test_a_retry_after_stripe_s_answer_was_lost_gets_the_same_token_back(stripe, sync):
    """Stripe issued the token, but its answer never arrived, so the checkout wasn't completed. Paying it again with
    the same idempotency key, within the same minute, sends the same request with the same Idempotency-Key, and Stripe
    answers with the token it issued: one token, never two. (A retry once the minute has turned is the next test's.)"""
    clear_of_the_minute_s_end()  # both tries within one minute, as a retry soon after is
    b = Business()
    b.handlers = {"com.stripe.payments": [HANDLER]}
    shop = attached("ucp", b)
    issue = ucp.issue_shared_payment_token(shop, base_url=stripe.url, key=KEY, payment_method=CARD)
    q = provo.quote(UCP, rails=[shop], options=provo.ucp(cart=cart()))

    def pay():
        given = {"options": provo.ucp(cart=cart(), checkout=q, credential=issue), **block("trip-42_flight-out")}
        if sync:
            return provo.pay(UCP, rails=[shop], **given)

        async def through_async():  # a client of its own, in its own event loop
            mine = attached("ucp", b, sync=False)
            step = ucp.issue_shared_payment_token(mine, base_url=stripe.url, key=KEY, payment_method=CARD)
            given["options"] = provo.ucp(cart=cart(), checkout=q, credential=step)
            return await provo.apay(UCP, rails=[mine], **given)

        return asyncio.run(through_async())

    stripe.mode = "lost"
    p = pay()
    assert isinstance(p.error, stripe_sdk.APIConnectionError) and b.completes == 0  # no answer: complete not sent
    stripe.mode = "ok"
    p = pay()
    assert p.receipt is not None
    assert p.receipt.status == "settled"
    first, again = stripe.issued
    assert first["idempotency"] == again["idempotency"] and first["fields"] == again["fields"]
    assert stripe.minted == ["spt_test_1"]  # issued once
    assert b.seen_payments[-1]["instruments"][0]["credential"]["token"] == "spt_test_1"


def test_a_retry_after_the_minute_turned_is_a_new_request_under_a_new_key():
    """The token's expiry is rounded up to the whole minute, so a retry within that minute is the same request under
    the same Idempotency-Key, and Stripe gives the token it issued back. Once the minute has turned, the expiry is a
    minute later: another request, so another key, as Stripe refuses a key reused with other parameters. That retry
    gets a new token; the first, whose answer was lost, was never given to anyone and expires unused. Catches a key
    that ignores the expiry (Stripe's idempotency_error on every retry across a minute), or an expiry not rounded
    (a new token on every retry)."""
    minute = 1_800_000_000  # 2027-01-15T08:00:00Z, a whole minute

    def request(now: float) -> tuple[int, str, str]:
        at, expires = _spt.expiry(900, now=now)
        fields = _spt.params(
            payment_method=CARD, seller=SELLER, max_minor=89900, currency="USD", expires_at=at, metadata={}
        )
        return at, expires, _spt.idempotency_key("trip-42_flight-out", fields)

    first = request(minute + 0.5)
    assert first[:2] == (minute + 960, iso(minute + 960))  # up to a minute longer than asked, never less
    assert request(minute + 59.999) == first  # a retry within the minute: the same request, the same key
    after = request(minute + 60.5)
    assert after[:2] == (minute + 1020, iso(minute + 1020)) and after[2] != first[2]
    assert request(minute)[0] == minute + 900  # on a whole minute: exactly as long as asked


@needs("ucp_sdk")
def test_each_token_request_s_idempotency_key_is_the_payment_s_and_the_request_s(stripe):
    """Catches two payments, or two requests of one payment (another total), sharing an Idempotency-Key (Stripe would
    refuse the second, or give back the first's token), or a key past Stripe's 255 characters."""

    def pay_once(key, total=89900):
        b = Business(total=total)
        b.handlers = {"com.stripe.payments": [HANDLER]}
        shop = attached("ucp", b)
        issue = ucp.issue_shared_payment_token(shop, base_url=stripe.url, key=KEY, payment_method=CARD)
        provo.pay(UCP, rails=[shop], options=provo.ucp(cart=cart(), credential=issue), **block(key))
        return stripe.issued[-1]["idempotency"]

    first = pay_once("trip-42_flight-out")
    assert first.startswith("provo-spt:") and first.endswith(":trip-42_flight-out")
    assert pay_once("trip-43_flight-out") != first  # another payment
    assert pay_once("trip-42_flight-out", total=90000) != first  # the same payment, another request
    assert len(pay_once("x" * 300)) == 255  # Stripe's longest
    assert len(set(stripe.minted)) == 4  # each a token of its own


@needs("ucp_sdk")
def test_under_ap2_the_offer_names_the_stripe_profile_before_the_mandates_decide():
    """Under UCP's AP2 extension the payment is decided (ucp.mandates) before the credential step runs, so the
    business's Stripe profile goes on the offer then: a vault issues a token only to the profile the approved offer
    names. A checkout whose business takes no Stripe token names none."""
    from linkhash.provo._internal._checkouts import _name_stripe_profile
    from linkhash.provo._internal.block._state import current

    def opened(handlers):
        b = Business()
        b.handlers = handlers
        http = httpx.Client(
            transport=httpx.MockTransport(b), headers={"UCP-Agent": 'profile="https://agent.example/p"'}
        )
        return http.post(f"{UCP}/checkout-sessions", json=cart()).json()

    with provo.payment(**block("ap2-profile")):
        _name_stripe_profile(opened({"com.stripe.payments": [HANDLER]}))
        assert present(current()).stripe_profile == SELLER
    with provo.payment(**block("ap2-none")):
        _name_stripe_profile(opened({}))
        assert present(current()).stripe_profile is None


def test_the_offer_decided_keeps_the_stripe_profile_a_vault_issues_the_token_to():
    """Catches every UCP checkout through a vault refused: the offer, as decided and on the receipt, kept the standard
    fields only, so the vault never saw the Stripe profile it may issue the token to."""
    from linkhash.provo.spec.receipt import offer_object

    offer = {
        "amount": {"amount": "0.5", "currency": "USD"},
        "offerRef": "chk_1",
        "payTo": "http://shop.test",
        "stripeProfile": SELLER,
    }
    assert present(offer_object(offer, "ucp"))["stripeProfile"] == SELLER
    assert "stripeProfile" not in present(offer_object({**offer, "stripeProfile": None}, "ucp"))
