"""Live: UCP checkouts paid with real Stripe shared payment tokens, in test mode. The business is the library's UCP
stand-in (tests/support/ucp_business.py, answering as UCP's REST binding does), its checkouts naming the seller
sandbox's Stripe profile in Stripe's handler (com.stripe.payments); at complete it charges the token it's paid with
from that sandbox, as a business does, and answers payment_failed when Stripe refuses. The token is the agent's:
ucp.issue_shared_payment_token issues it from the agent's sandbox for each checkout, through provo.pay. A checkout
paid within its token settles; a token the agent capped below the total is refused by Stripe, and the receipt says
the agent's own limit refused it (limit_exceeded). Both receipts are one chain, verified. Test mode moves no money.

Runs only with PROVO_LIVE_TESTNET=1 and both sandboxes (tests/support/stripe_sandboxes.py):

    PROVO_LIVE_TESTNET=1 PROVO_STRIPE_TEST_KEY_FILE=... PROVO_STRIPE_SELLER_KEY_FILE=... \\
    PROVO_STRIPE_SELLER_PROFILE=profile_... \\
    uv run --group rails pytest tests/integration/live/test_ucp_checkout.py -v -s
"""

import json
import os
import uuid

import pytest

pytest.importorskip("httpx", reason="install with: uv run --group rails ...")
pytest.importorskip("ucp_sdk", reason="install with: uv run --group rails ...")
stripe = pytest.importorskip("stripe", reason="install with: uv run --group rails ...")
if os.environ.get("PROVO_LIVE_TESTNET") != "1":
    pytest.skip("set PROVO_LIVE_TESTNET=1 to run against Stripe test mode", allow_module_level=True)

import httpx  # noqa: E402
from support.served import served  # noqa: E402
from support.servers import stop  # noqa: E402
from support.stripe_sandboxes import CARD, charge, sandboxes  # noqa: E402
from support.ucp_business import BASE, UCP_AGENT, Business, instrument  # noqa: E402

from linkhash import provo  # noqa: E402
from linkhash.provo import NO_POLICY, LocalSigner, verify  # noqa: E402
from linkhash.provo.rails import ucp  # noqa: E402
from linkhash.provo.rails.ucp import UCPChecks  # noqa: E402

AGENT, SELLER, PROFILE = sandboxes()
TOTAL = 100  # 1.00 USD


class ChargingBusiness(Business):
    """The UCP stand-in, charging the token it's paid with from the seller's sandbox when it's asked to complete."""

    def __init__(self, run: str):
        super().__init__(total=TOTAL)
        self.run, self.charges = run, []
        handler = {"id": "stripe_payments", "version": "2026-06-25"}
        self.handlers = {
            "com.stripe.payments": [{**handler, "config": {"environment": "testmode", "business_profile": PROFILE}}]
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/complete"):
            paid_with = json.loads(request.content)["payment"]["instruments"][0]["credential"]
            assert isinstance(self.total, int)  # in minor units, as Stripe charges it
            try:
                self.charges.append(charge(SELLER, paid_with["token"], self.total, key=f"{self.run}-{self.completes}"))
                self.mode = "ok"
            except stripe.InvalidRequestError:  # Stripe refused the token: nothing was charged
                self.mode = "declined"
        return super().__call__(request)


def test_ucp_checkouts_paid_with_real_tokens():
    run, signer = uuid.uuid4().hex[:12], LocalSigner.generate()
    b = ChargingBusiness(run)
    url, server = served(b, BASE)  # the business on a local server, charging from the seller's sandbox
    http = httpx.Client(headers=UCP_AGENT)
    shop = ucp.attach(signer, http, policy=NO_POLICY)
    try:
        cart = {"line_items": [{"item": {"id": "room"}, "quantity": 1}], "payment": instrument()}

        issue = ucp.issue_shared_payment_token(shop, key=AGENT, payment_method=CARD)
        paid = provo.pay(
            url,
            rails=[shop],
            options=provo.ucp(cart=cart, credential=issue),
            agent_name="trip-agent",
            idempotency_key=f"{run}-room",
            prev_hash=None,
        )
        assert paid.receipt is not None
        r = paid.receipt.to_dict()
        assert r["outcome"]["status"] == "settled", r["outcome"]
        assert r["intent"]["maxMoney"] == {"amount": "1", "currency": "USD"}  # the token's limit: the checkout's total
        (pi,) = b.charges
        assert (pi["status"], pi["amount"]) == ("succeeded", TOTAL)
        print(f"\ncharged 1.00 USD in the seller's sandbox: {pi['id']}")

        capped = ucp.issue_shared_payment_token(shop, key=AGENT, payment_method=CARD, limit=50)  # 0.50 USD, below it
        refused = provo.pay(
            url,
            rails=[shop],
            options=provo.ucp(cart=cart, credential=capped),
            agent_name="trip-agent",
            idempotency_key=f"{run}-room-2",
            prev_hash=paid.receipt.receipt_hash,
        )
        assert refused.receipt is not None
        out = refused.receipt.to_dict()["outcome"]
        assert (out["status"], out["error"]["code"]) == ("failed", "limit_exceeded"), out  # the agent's own limit
        assert len(b.charges) == 1  # Stripe charged nothing for it

        report = verify(
            [paid.receipt.to_dict(), refused.receipt.to_dict()], [signer.public_key()], checks=[UCPChecks()]
        )
        assert report.ok, report.error
    finally:  # the merchant's server and the agent's client, closed even when a check fails
        http.close()
        stop(server)
