"""Stripe's two test-mode sandboxes, for the live checkout tests: the agent's, which issues shared payment tokens
($PROVO_STRIPE_TEST_KEY_FILE names the file holding its key), and a seller's, which charges them
($PROVO_STRIPE_SELLER_KEY_FILE, its Stripe profile in $PROVO_STRIPE_SELLER_PROFILE). Two, since Stripe won't let an
account issue a token to its own profile (Stripe's rule), as a real agent and shop are two accounts. Test keys only:
a live key stops the run before any request is made."""

import json
import os
from pathlib import Path

import pytest

PREVIEW = "2026-09-30.preview"  # the Stripe-Version a granted token is charged on (Stripe's API for it is a preview)
CARD = "pm_card_visa"  # Stripe's test Visa, a PaymentMethod every test-mode account has


def _key(variable: str) -> str | None:
    path = os.environ.get(variable)
    if not path or not Path(path).expanduser().is_file():
        return None
    return Path(path).expanduser().read_text().strip() or None


def sandboxes() -> tuple[str, str, str]:
    """(the agent's key, the seller's key, the seller's Stripe profile). Without them the test module skips; with a key
    that isn't a test key, the run stops."""
    agent, seller = _key("PROVO_STRIPE_TEST_KEY_FILE"), _key("PROVO_STRIPE_SELLER_KEY_FILE")
    profile = os.environ.get("PROVO_STRIPE_SELLER_PROFILE", "").strip()
    if not (agent and seller and profile):
        pytest.skip(
            "set PROVO_STRIPE_TEST_KEY_FILE, PROVO_STRIPE_SELLER_KEY_FILE and PROVO_STRIPE_SELLER_PROFILE (the guide, "
            "docs/testnets.md)",
            allow_module_level=True,
        )
    if not all(k.startswith(("sk_test_", "rk_test_")) for k in (agent, seller)):
        pytest.exit("the Stripe keys must be test-mode keys (sk_test_... or rk_test_...), never live ones", 3)
    if not profile.startswith("profile_"):
        pytest.exit("PROVO_STRIPE_SELLER_PROFILE: the seller sandbox's Stripe profile (profile_...)", 3)
    return agent, seller, profile


def charge(seller_key: str, token: str, amount: int, *, key: str, currency: str = "usd") -> dict:
    """What a seller does with a token it's granted: one PaymentIntent from it, confirmed, with its own key (Stripe's
    API for granted tokens, a preview). key: the request's Idempotency-Key. Returns the PaymentIntent; raises Stripe's
    error when Stripe refuses it (over the token's limit, used up, expired, a declined card)."""
    import stripe

    r = stripe.StripeClient(seller_key).raw_request(
        "post",
        "/v1/payment_intents",
        amount=amount,
        currency=currency,
        payment_method_data={"shared_payment_granted_token": token},
        confirm=True,
        automatic_payment_methods={"enabled": True, "allow_redirects": "never"},
        stripe_version=PREVIEW,
        idempotency_key=key[:255],
    )
    return json.loads(r.body)
