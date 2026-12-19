"""Live: Stripe's shared payment tokens in test mode, as Provo asks for them (the checkout rails' credential step,
ucp.issue_shared_payment_token): the agent's sandbox issues one to the seller's Stripe profile, limited to an amount,
and the seller's sandbox charges it. Stripe holds it to what Provo asked: the same request with the same
Idempotency-Key gets the same token back (what a retry after a lost answer relies on), a charge over its limit is
refused and leaves it usable, and it pays once: one charge uses it up, even below its limit. Test mode moves no
money.

Runs only with PROVO_LIVE_TESTNET=1 and both sandboxes (tests/support/stripe_sandboxes.py):

    PROVO_LIVE_TESTNET=1 PROVO_STRIPE_TEST_KEY_FILE=... PROVO_STRIPE_SELLER_KEY_FILE=... \\
    PROVO_STRIPE_SELLER_PROFILE=profile_... \\
    uv run --group rails pytest tests/integration/live/test_stripe_tokens.py -v -s
"""

import os
import uuid

import pytest

stripe = pytest.importorskip("stripe", reason="install with: uv run --group rails ...")
if os.environ.get("PROVO_LIVE_TESTNET") != "1":
    pytest.skip("set PROVO_LIVE_TESTNET=1 to run against Stripe test mode", allow_module_level=True)

import httpx  # noqa: E402
from support.stripe_sandboxes import CARD, charge, sandboxes  # noqa: E402

from linkhash.provo import NO_POLICY, LocalSigner, payment  # noqa: E402
from linkhash.provo.rails import ucp  # noqa: E402

AGENT, SELLER, PROFILE = sandboxes()
# never called
SHOP = ucp.attach(LocalSigner.generate(), httpx.Client(base_url="https://shop.example/ucp"), policy=NO_POLICY)


def issuer():
    """The checkout rails' credential step, as a UCP checkout's pay() runs it: the agent's sandbox issues a token to
    the seller's profile. Called with a checkout (its id, currency and total), inside the payment's block."""
    return ucp.issue_shared_payment_token(SHOP, key=AGENT, payment_method=CARD, seller=PROFILE)


def issued(step, checkout: dict) -> dict:
    """What the credential step gives for checkout, called as a sync step is (a coroutine only for an async one)."""
    got = step(checkout)
    assert isinstance(got, dict), got
    return got


def checkout(max_minor: int, run: str) -> dict:
    return {"id": f"chk_live_{run}", "currency": "usd", "totals": [{"type": "total", "amount": max_minor}]}


def test_a_retry_gets_the_same_token_and_a_charge_over_its_limit_leaves_it_usable():
    run = uuid.uuid4().hex[:12]
    step = issuer()
    with payment(agent_name="live", idempotency_key=f"live-{run}", prev_hash=None):
        token = issued(step, checkout(100, run))["token"]
        assert token.startswith("spt_")
        again = issued(step, checkout(100, run))["token"]  # a retry: the same request, with the payment's own key
    assert again == token  # the token Stripe issued, not a second
    with pytest.raises(stripe.InvalidRequestError, match="greater than the remaining amount"):
        charge(SELLER, token, 101, key=f"{run}-over")  # over its limit: refused, nothing charged
    paid = charge(SELLER, token, 100, key=f"{run}-paid")  # the refusal didn't use it up (Stripe's rule)
    assert (paid["status"], paid["amount"], paid["currency"]) == ("succeeded", 100, "usd")
    print(f"\ncharged 1.00 USD in the seller's sandbox: {paid['id']}")


def test_a_token_pays_once_even_below_its_limit():
    run = uuid.uuid4().hex[:12]
    with payment(agent_name="live", idempotency_key=f"live-{run}", prev_hash=None):
        token = issued(issuer(), checkout(100, run))["token"]
    paid = charge(SELLER, token, 60, key=f"{run}-part")
    assert (paid["status"], paid["amount"]) == ("succeeded", 60)
    with pytest.raises(stripe.InvalidRequestError, match="deactivated"):  # the 0.40 left can't be charged
        charge(SELLER, token, 40, key=f"{run}-rest")
