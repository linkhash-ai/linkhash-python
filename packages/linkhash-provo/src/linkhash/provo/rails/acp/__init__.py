"""The ACP (Agentic Commerce Protocol) rail: signed receipts for the checkouts your agent completes.

ACP has no client SDK: you call the merchant's checkout endpoints, and your payment provider's `delegate_payment`,
with your own httpx client. `attach()` adds event hooks to that client and returns it. Each `payment()` block that
completes a checkout gets one receipt, linked to your previous one. `resolve()` asks the merchant again about an
open checkout, and `ACPChecks` checks ACP receipts in `provo.verify()`.

    from linkhash.provo import LocalSigner, payment
    from linkhash.provo.rails.acp import attach

    shop = attach(LocalSigner(agent_seed), httpx.AsyncClient(base_url=merchant, headers=auth), policy=limits)
    with payment(agent_name="trip-agent", idempotency_key="trip-ticket", prev_hash=last_hash) as p:
        session = (await shop.post("/checkout_sessions", json=cart)).json()
        await shop.post(f"/checkout_sessions/{session['id']}/complete", json={"payment_data": ...})
    last_hash = p.receipt.receipt_hash
"""

from ._attach import attach
from ._checks import ACPChecks
from ._conformance import pov_outcome  # for the outcome vocabulary's conformance vectors
from ._credential import delegate_payment, issue_shared_payment_token, providers
from ._money_back import money_back
from ._outcome import session_outcome
from ._quote import aquote, quote
from ._resolve import aresolve, resolve

__all__ = [
    "ACPChecks",
    "aquote",
    "aresolve",
    "attach",
    "delegate_payment",
    "issue_shared_payment_token",
    "money_back",
    "pov_outcome",
    "providers",
    "quote",
    "resolve",
    "session_outcome",
]
