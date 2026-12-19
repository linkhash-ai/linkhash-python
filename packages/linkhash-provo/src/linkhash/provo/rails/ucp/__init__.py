"""The UCP (Universal Commerce Protocol) rail: watch your checkout calls and get a signed receipt per checkout.

`attach()` watches an httpx client over UCP's REST binding, and `attach_mcp()` an MCP client session over its MCP
binding. `mandates()` and the other AP2 functions handle UCP's AP2 mandates extension. `resolve()` asks the
business again about an open checkout, and `UCPChecks` adds UCP's own checks to `provo.verify()`.

    from linkhash.provo import LocalSigner, payment
    from linkhash.provo.rails.ucp import attach

    shop = attach(LocalSigner(agent_seed), httpx.AsyncClient(base_url=business, headers=ucp_agent), policy=limits)
    with payment(agent_name="trip-agent", idempotency_key="trip-ticket", prev_hash=last_hash) as p:
        checkout = (await shop.post("/checkout-sessions", json=cart)).json()
        await shop.post(f"/checkout-sessions/{checkout['id']}/complete", json={"payment": ...})
    last_hash = p.receipt.receipt_hash
"""

from ._ap2 import BusinessKeys, amandates, checkout_jwt, mandates, verify_merchant_authorization
from ._attach import attach, attach_mcp
from ._checks import UCPChecks
from ._common import MandateRequired, MerchantAuthorizationInvalid
from ._conformance import pov_outcome  # the outcome vocabulary's conformance mapping
from ._credential import business_profile, issue_shared_payment_token, tokenize
from ._models import read_checkout
from ._money_back import money_back
from ._outcome import checkout_outcome
from ._quote import aquote, aquote_mcp, quote
from ._resolve import aresolve, aresolve_mcp, resolve

__all__ = [
    "BusinessKeys",
    "MandateRequired",
    "MerchantAuthorizationInvalid",
    "UCPChecks",
    "amandates",
    "aquote",
    "aquote_mcp",
    "aresolve",
    "aresolve_mcp",
    "attach",
    "attach_mcp",
    "business_profile",
    "checkout_jwt",
    "checkout_outcome",
    "issue_shared_payment_token",
    "mandates",
    "money_back",
    "pov_outcome",
    "quote",
    "read_checkout",
    "resolve",
    "tokenize",
    "verify_merchant_authorization",
]
