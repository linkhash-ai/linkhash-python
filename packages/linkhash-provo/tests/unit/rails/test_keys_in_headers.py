"""Your idempotency key, wherever a rail takes it in a header. A header can't hold every text a key may be, so one it
can't hold goes as its hash: the same for each try of a payment, and never left out."""

import json
import re

import pytest

httpx = pytest.importorskip("httpx")

from support.acp_merchant import Merchant  # noqa: E402
from support.sdks import CHECKOUT_RAILS  # noqa: E402
from support.stripe_tokens import SELLER, StripeTokens  # noqa: E402
from support.ucp_business import Business  # noqa: E402
from support.values import present  # noqa: E402

from linkhash.provo import NO_POLICY, LocalSigner, Money, OnePaymentPerBlock, payment, verify  # noqa: E402
from linkhash.provo.rails import acp, ucp  # noqa: E402

SIGNER = LocalSigner(bytes(range(32)))
HASHED = re.compile(r"provo_[0-9a-f]{64}")
UNHOLDABLE = ["commande-é1", "注文-1", "a\nb", " spaced"]
LONG = "k" * 300  # each rail takes 255 characters at most
RAILS = {
    "acp": (acp, Merchant, "/checkout_sessions", {"payment_data": {}}),
    "ucp": (ucp, Business, "/checkout-sessions", {"payment": {"instruments": []}}),
}


@pytest.mark.parametrize("key", [*UNHOLDABLE, LONG])
@pytest.mark.parametrize("rail", CHECKOUT_RAILS)
def test_a_checkout_is_completed_once_under_any_key(rail, key):
    """Catches a complete sent with no key and not recorded as sent: a second one then goes out, and can charge."""
    package, seller, path, body = RAILS[rail]
    seen = seller()
    http = httpx.Client(
        base_url="https://shop.example",
        transport=httpx.MockTransport(seen),
        headers={"UCP-Agent": 'profile="https://agent.example/p"'},
    )
    shop = package.attach(SIGNER, http, policy=NO_POLICY)
    with payment(agent_name="a", idempotency_key=key, prev_hash=None) as p:
        session = shop.post(path, json={}).json()
        shop.post(f"{path}/{session['id']}/complete", json=body)
        with pytest.raises(OnePaymentPerBlock):
            shop.post(f"{path}/{session['id']}/complete", json=body)
    r = present(p.receipt).to_dict()
    assert r["outcome"]["status"] == "settled" and r["idempotencyKey"] == key
    assert verify([r], [SIGNER.public_key()]).ok
    (sent,) = seen.seen_keys
    assert sent == LONG[:255] if key == LONG else HASHED.fullmatch(sent)


def test_a_stripe_token_is_asked_for_under_any_key():
    pytest.importorskip("stripe")
    stripe = StripeTokens()
    try:
        shop = acp.attach(SIGNER, httpx.Client(transport=httpx.MockTransport(Merchant())), policy=NO_POLICY)
        step = acp.issue_shared_payment_token(
            shop, base_url=stripe.url, key="sk_test_agent", payment_method="pm_card_visa", merchant=SELLER
        )
        session = {"id": "cs_1", "currency": "usd", "totals": [{"type": "total", "amount": 100}]}
        for key in UNHOLDABLE:
            with payment(agent_name="a", idempotency_key=key, prev_hash=None):
                step(session)
        keys = [i["idempotency"].rpartition(":")[2] for i in stripe.issued]
        assert len(set(keys)) == len(UNHOLDABLE) and all(HASHED.fullmatch(k) for k in keys)
    finally:
        stripe.close()


@pytest.mark.parametrize("issuer", ["stripe", "lithic"])
def test_a_card_is_issued_under_any_key(issuer):
    sdk = pytest.importorskip(issuer)
    sent = []

    if issuer == "lithic":
        from linkhash.provo.rails.card import lithic as card

        def answer(request):
            if request.method == "POST" and request.url.path == "/v1/cards":
                sent.append(request.headers["Idempotency-Key"])
            made = {"token": "c1", "state": "OPEN", "spend_limit": 100, "spend_limit_duration": "FOREVER"}
            return httpx.Response(200, json=made | {"type": "VIRTUAL", "last_four": "4242"})

        client = sdk.Lithic(api_key="k", http_client=httpx.Client(transport=httpx.MockTransport(answer)))
        cards = card.attach(SIGNER, client, policy=NO_POLICY, issuing=True)
    else:
        from linkhash.provo.rails.card import stripe as card

        class Http(sdk.HTTPClient):
            name = "stand-in"

            def request(self, method, url, headers, post_data=None):
                if method == "post" and url.endswith("/v1/issuing/cards"):
                    headers["Idempotency-Key"].encode("ascii")  # what a header can carry
                    sent.append(headers["Idempotency-Key"])
                limits = [{"amount": 100, "interval": "all_time", "categories": []}]
                made = {"id": "ic_1", "object": "issuing.card", "status": "active", "currency": "usd", "last4": "4242"}
                return json.dumps(made | {"spending_controls": {"spending_limits": limits}}), 200, {}

        client = sdk.StripeClient("sk_test_x", http_client=Http())
        cards = card.attach(SIGNER, client, policy=NO_POLICY, issuing=True, cardholder="ich_1")
    for key in (*UNHOLDABLE, LONG):
        with payment(agent_name="a", idempotency_key=key, prev_hash=None):
            cards.issue(Money("1.00", "USD"), merchant="Shop")
    assert sent.pop() == f"provo-card:{LONG}"[:255]
    assert len(set(sent)) == len(UNHOLDABLE) and all(HASHED.fullmatch(k.removeprefix("provo-card:")) for k in sent)
