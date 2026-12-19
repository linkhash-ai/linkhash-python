"""Live: ACP checkouts paid with real Stripe shared payment tokens, in test mode. The merchant is the library's ACP
stand-in (tests/support/acp_merchant.py, answering as ACP's 2026-04-17 spec does); at complete it charges the token in
payment_data from the seller's sandbox, as a merchant does, and declines when Stripe refuses. The token is the
agent's: acp.issue_shared_payment_token issues it from the agent's sandbox to the merchant's Stripe profile for each
checkout session, through provo.pay. A session paid within its token settles; a token the agent capped below the
total is refused by Stripe, and the receipt says the agent's own limit refused it (limit_exceeded). Both receipts are
one chain, verified. Test mode moves no money.

Runs only with PROVO_LIVE_TESTNET=1 and both sandboxes (tests/support/stripe_sandboxes.py):

    PROVO_LIVE_TESTNET=1 PROVO_STRIPE_TEST_KEY_FILE=... PROVO_STRIPE_SELLER_KEY_FILE=... \\
    PROVO_STRIPE_SELLER_PROFILE=profile_... \\
    uv run --group rails pytest tests/integration/live/test_acp_checkout.py -v -s
"""

import json
import os
import uuid

import pytest

pytest.importorskip("httpx", reason="install with: uv run --group rails ...")
stripe = pytest.importorskip("stripe", reason="install with: uv run --group rails ...")


if os.environ.get("PROVO_LIVE_TESTNET") != "1":
    pytest.skip("set PROVO_LIVE_TESTNET=1 to run against Stripe test mode", allow_module_level=True)

import httpx  # noqa: E402
from support.acp_merchant import BASE, Merchant  # noqa: E402
from support.served import served  # noqa: E402
from support.servers import stop  # noqa: E402
from support.stripe_sandboxes import CARD, charge, sandboxes  # noqa: E402

from linkhash import provo  # noqa: E402
from linkhash.provo import NO_POLICY, LocalSigner, verify  # noqa: E402
from linkhash.provo.rails import acp  # noqa: E402
from linkhash.provo.rails.acp import ACPChecks  # noqa: E402

AGENT, SELLER, PROFILE = sandboxes()
TOTAL = 100  # 1.00 USD


class ChargingMerchant(Merchant):
    """The ACP stand-in, at TOTAL, charging the token it's paid with from the seller's sandbox at complete."""

    def __init__(self, run: str):
        super().__init__()
        self.run, self.charges = run, []

    def session(self, status=None, order=False, messages=()):
        s = super().session(status, order, messages)
        s["totals"] = [
            {"type": "subtotal", "display_text": "Subtotal", "amount": TOTAL},
            {"type": "total", "display_text": "Total", "amount": TOTAL},
        ]
        return s

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/complete"):
            paid_with = json.loads(request.content)["payment_data"]["instrument"]["credential"]
            try:
                self.charges.append(charge(SELLER, paid_with["token"], TOTAL, key=f"{self.run}-{self.completes}"))
                self.mode = "ok"
            except stripe.InvalidRequestError:  # Stripe refused the token: nothing was charged
                self.mode = "declined"
        return super().__call__(request)


def test_acp_checkouts_paid_with_real_tokens():
    run, signer = uuid.uuid4().hex[:12], LocalSigner.generate()
    m = ChargingMerchant(run)
    url, server = served(m, BASE)  # the merchant on a local server, charging from the seller's sandbox
    http = httpx.Client()
    shop = acp.attach(signer, http, policy=NO_POLICY)
    try:
        cart = {"line_items": [{"id": "fare", "quantity": 1}]}

        issue = acp.issue_shared_payment_token(shop, key=AGENT, payment_method=CARD, merchant=PROFILE)
        paid = provo.pay(
            url,
            rails=[shop],
            options=provo.acp(cart=cart, credential=issue),
            agent_name="trip-agent",
            idempotency_key=f"{run}-fare",
            prev_hash=None,
        )
        assert paid.receipt is not None
        r = paid.receipt.to_dict()
        assert r["outcome"]["status"] == "settled", r["outcome"]
        assert r["railDetail"]["allowanceMaxMinor"] == TOTAL and r["railDetail"]["allowanceMerchantId"] == PROFILE
        (pi,) = m.charges
        assert (pi["status"], pi["amount"]) == ("succeeded", TOTAL)
        print(f"\ncharged 1.00 USD in the seller's sandbox: {pi['id']}")

        m.state = "ready_for_payment"  # a new session (this merchant keeps its last one's status)
        capped = acp.issue_shared_payment_token(shop, key=AGENT, payment_method=CARD, merchant=PROFILE, limit=50)
        refused = provo.pay(
            url,
            rails=[shop],
            options=provo.acp(cart=cart, credential=capped),
            agent_name="trip-agent",
            idempotency_key=f"{run}-fare-2",
            prev_hash=paid.receipt.receipt_hash,
        )
        assert refused.receipt is not None
        out = refused.receipt.to_dict()["outcome"]
        assert (out["status"], out["error"]["code"]) == ("failed", "limit_exceeded"), out  # the agent's own limit
        assert len(m.charges) == 1  # Stripe charged nothing for it

        receipts = [paid.receipt.to_dict(), refused.receipt.to_dict()]
        report = verify(receipts, [signer.public_key()], checks=[ACPChecks()])
        assert report.ok, report.error
    finally:  # the merchant's server and the agent's client, closed even when a check fails
        http.close()
        stop(server)
