"""Each checkout and card rail's own cap per payment, max_amount_per_payment ({currency: amount}), as attach() takes it:
the most one payment may cost on that rail, as the x402 SDK's and pympp's caps are on theirs. It's decided before any
credential is asked for, whoever would issue it (your step, a credential provider), so a payment over it is refused
(policy_blocked) with nothing issued or sent, and a currency it doesn't name is refused too: Provo converts nothing.
Offline, against in-memory businesses and the issuers' stand-ins."""

import pytest

httpx = pytest.importorskip("httpx", reason="install with: uv run --group rails ...")

from support.acp_merchant import BASE as ACP  # noqa: E402
from support.acp_merchant import Merchant  # noqa: E402
from support.checkout_shop import COMPLETE, Shop  # noqa: E402
from support.sdks import CHECKOUT_RAILS, needs  # noqa: E402
from support.ucp_business import BASE as UCP  # noqa: E402
from support.ucp_business import Business, instrument  # noqa: E402
from support.values import present  # noqa: E402

from linkhash import provo  # noqa: E402
from linkhash.provo import NO_POLICY, LocalSigner, Money, PolicyBlocked  # noqa: E402
from linkhash.provo.rails import acp, ucp  # noqa: E402

SIGNER = LocalSigner(bytes(range(32)))
PROFILE = "https://agent.example/.well-known/ucp"


def block(key):
    return {"agent_name": "trip-agent", "idempotency_key": key, "prev_hash": None}


class Step:
    """A credential step that counts each time it's asked, as a credential provider's would be."""

    def __init__(self, credential):
        self.credential, self.asked = credential, 0

    def __call__(self, checkout):
        self.asked += 1
        return self.credential


def ucp_pay(business, step, **attached):
    http = httpx.Client(transport=httpx.MockTransport(business), headers={"UCP-Agent": f'profile="{PROFILE}"'})
    shop = ucp.attach(SIGNER, http, policy=NO_POLICY, **attached)
    cart = {"line_items": [{"item": {"id": "fares"}, "quantity": 1}], "payment": instrument()}
    return provo.pay(UCP, rails=[shop], options=provo.ucp(cart=cart, credential=step), **block("u1"))


def acp_pay(merchant, step, **attached):
    shop = acp.attach(SIGNER, httpx.Client(transport=httpx.MockTransport(merchant)), policy=NO_POLICY, **attached)
    cart = {"line_items": [{"id": "fares", "quantity": 1}]}
    return provo.pay(ACP, rails=[shop], options=provo.acp(cart=cart, credential=step), **block("a1"))


SPT = {"type": "stripe_payment_token", "token": "spt_1"}
DELEGATED = {"instrument": {"type": "card", "credential": {"type": "spt", "token": "vt_1"}}}


@needs("ucp_sdk")
def test_a_ucp_checkout_over_the_rail_s_cap_is_refused_before_its_credential_is_asked_for():
    """Catches the cap checked only at complete (after a credential provider issued a token), or not at all."""
    b, step = Business(total=60000), Step(SPT)  # 600.00 USD
    with pytest.raises(PolicyBlocked, match=r"over UCP's max_amount_per_payment: 600 USD, more than its 100") as e:
        ucp_pay(b, step, max_amount_per_payment={"USD": "100"})
    assert e.value.payment is not None
    assert e.value.payment.receipt is not None
    assert e.value.payment.receipt.status == "policy_blocked"
    assert step.asked == 0 and b.completes == 0  # no credential issued, nothing sent


@needs("ucp_sdk")
def test_a_ucp_checkout_at_or_under_the_cap_pays():
    """Catches a cap that refuses what it allows (an amount equal to it included)."""
    b, step = Business(total=10000), Step(SPT)  # 100.00 USD: the cap itself
    p = ucp_pay(b, step, max_amount_per_payment={"USD": "100"})
    assert p.receipt is not None
    assert p.receipt.status == "settled" and step.asked == 1 and b.completes == 1


@needs("ucp_sdk")
def test_a_ucp_checkout_in_a_currency_the_cap_doesn_t_name_is_refused():
    """Catches a cap read as no cap for a currency it doesn't name: Provo converts nothing."""
    b, step = Business(total=100), Step(SPT)  # 1.00 USD
    with pytest.raises(PolicyBlocked, match=r"UCP's max_amount_per_payment names no cap in USD \(EUR\)"):
        ucp_pay(b, step, max_amount_per_payment={"EUR": "100"})
    assert step.asked == 0 and b.completes == 0


@needs("ucp_sdk")
def test_a_cap_s_default_applies_to_a_currency_it_doesn_t_name_and_says_so(caplog):
    """ "default": the cap for any currency the cap doesn't name, logged with the currency each time it's used (an
    amount without a currency is a different sum in each). Catches the default ignored, or used unsaid."""
    caplog.set_level("WARNING", logger="linkhash.provo")
    cap = {"max_amount_per_payment": {"EUR": "100", "default": "50"}}
    b, step = Business(total=6000), Step(SPT)  # 60.00 USD: under EUR's cap, over the default
    with pytest.raises(PolicyBlocked, match=r"over UCP's max_amount_per_payment: 60 USD, more than its 50"):
        ucp_pay(b, step, **cap)
    assert "UCP: max_amount_per_payment names no cap in USD: its default applies, 50 USD" in caplog.text
    caplog.clear()
    b, step = Business(total=4000), Step(SPT)  # 40.00 USD
    assert present(ucp_pay(b, step, **cap).receipt).status == "settled" and "its default applies, 50 USD" in caplog.text


@needs("ucp_sdk")
def test_with_no_cap_a_ucp_checkout_pays_whatever_its_total():
    """Catches a cap applied when none was given."""
    b, step = Business(total=60000), Step(SPT)
    assert present(ucp_pay(b, step).receipt).status == "settled" and step.asked == 1


def test_an_acp_checkout_over_the_rail_s_cap_is_refused_before_its_credential_is_asked_for():
    """The same on ACP: catches the cap checked after the delegated token, or not at all."""
    m, step = Merchant(), Step(DELEGATED)  # 899.00 USD
    with pytest.raises(PolicyBlocked, match=r"over ACP's max_amount_per_payment: 899 USD, more than its 500") as e:
        acp_pay(m, step, max_amount_per_payment={"USD": "500"})
    assert e.value.payment is not None
    assert e.value.payment.receipt is not None
    assert e.value.payment.receipt.status == "policy_blocked" and step.asked == 0 and m.completes == 0


def test_an_acp_checkout_under_the_cap_pays():
    m, step = Merchant(), Step(DELEGATED)
    p = acp_pay(m, step, max_amount_per_payment={"USD": "1000"})
    assert p.receipt is not None
    assert p.receipt.status == "settled" and step.asked == 1 and m.completes == 1


@needs("ucp_sdk")
def test_a_cap_is_given_per_currency_as_policies_take_their_limits():
    """Catches a cap taken in another form (a number, a bare amount): one amount per currency, as a string."""
    http = httpx.Client(transport=httpx.MockTransport(Business()))
    with pytest.raises(ValueError, match=r"max_amount_per_payment is \{currency: amount\}"):
        ucp.attach(SIGNER, http, policy=NO_POLICY, max_amount_per_payment="100")  # pyright: ignore[reportArgumentType]
    with pytest.raises(TypeError, match=r'max_amount_per_payment\["USD"\]: give the amount as a string'):
        acp.attach(
            SIGNER,
            httpx.Client(transport=httpx.MockTransport(Merchant())),
            policy=NO_POLICY,
            max_amount_per_payment={"USD": 1.5},  # pyright: ignore[reportArgumentType]
        )


def test_a_card_over_the_card_rail_s_cap_is_refused_before_it_s_used():
    """Cards: the card rail's cap, at the most the card can charge (its limit; or what issue() would limit it to).
    Catches a card used, or issued, past the rail's cap."""
    stripe = pytest.importorskip("stripe", reason="install with: uv run --group rails ...")
    from support.stripe_issuing import FakeIssuing

    from linkhash.provo.rails.card import stripe as card_stripe

    issuing = FakeIssuing()
    client = stripe.StripeClient("sk_test_fake", http_client=issuing)
    cards = card_stripe.attach(
        SIGNER, client, policy=NO_POLICY, issuing=True, cardholder="ich_test1", max_amount_per_payment={"USD": "100"}
    )
    over, under = issuing.own_card(50000), issuing.own_card(5000)  # limits: 500.00 and 50.00 USD
    refused = pytest.raises(
        PolicyBlocked, match=r"over the card rail's max_amount_per_payment: 500 USD, more than its 100"
    )
    with refused, provo.payment(agent_name="a", idempotency_key="c1", prev_hash=None) as p:
        cards.paying_with(over, merchant="Example Air")
    assert p.receipt is not None
    assert p.receipt.status == "policy_blocked"
    refused = pytest.raises(PolicyBlocked, match=r"over the card rail's max_amount_per_payment: 120 USD")
    with refused, provo.payment(agent_name="a", idempotency_key="c2", prev_hash=None) as q:
        cards.issue(Money("120.00", "USD"), merchant="Example Air", reveal=False)
    assert q.receipt is not None
    assert q.receipt.status == "policy_blocked" and issuing.creates == 0  # no card issued
    with provo.payment(agent_name="a", idempotency_key="c3", prev_hash=None):
        assert cards.paying_with(under, merchant="Example Air") == {"amount": "50", "currency": "USD"}


@pytest.mark.parametrize("seen", [True, False], ids=["unreadable", "never-seen"])
@pytest.mark.parametrize("rail", CHECKOUT_RAILS)
def test_a_checkout_whose_total_is_unknown_isn_t_completed_under_a_cap(rail, seen):
    """A total that can't be read, or a checkout not looked at in the block: the cap can't be held, so nothing is
    completed. Catches an unknown total taken as within the cap. No policy, which would refuse it on its own."""
    s = Shop(rail, {"c": {"total": "lots", "merchant": "m"}})
    http = s.client({"acp": acp, "ucp": ucp}[rail].attach, SIGNER, max_amount_per_payment={"USD": "1"})
    with pytest.raises(PolicyBlocked, match="unknown"), provo.payment(**block("k")) as p:
        if seen:
            http.get(f"/{s.path}/c")
        http.post(f"/{s.path}/c/complete", json=COMPLETE[rail])
    assert present(p.receipt).status == "policy_blocked" and s.completes == []
