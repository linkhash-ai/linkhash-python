"""AP2 mandates: the user's signed limits, on the UCP checkouts that carry them, under your policy.

The user's bank or agent provider signs an open AP2 mandate: how much per payment, in total, how often, to whom,
with what, and when. A mandate applies only where the protocol carries it, a UCP checkout under UCP's AP2
extension. Your policy decides every payment first, on every rail; a mandate never decides alone.

    from linkhash.provo import payment
    from linkhash.provo.mandates.ap2 import mandate
    from linkhash.provo.rails import ucp

    with mandate(open_mandate, issuer_key=bank_key, agent_key=agent_ap2_key, receipts=saved) as m:
        with payment(agent_name="trip-agent", idempotency_key="trip-flight", prev_hash=last) as p:
            closed = ucp.mandates(shop, checkout, credential_provider=PROVIDER)   # both closed mandates
            ...
        m.spent, m.left, m.uses

Afterward, `check_chain()` checks with no secret whether the receipts stayed within their mandates. AP2's SDK
(github.com/google-agentic-commerce/AP2, not on PyPI) is imported only when it is needed. See docs/mandates.md.
"""

from ._check_chain import MandateReport, check_chain
from ._checks import MandateChecks
from ._mandate import Mandate, mandate

__all__ = [
    "Mandate",
    "MandateChecks",
    "MandateReport",
    "check_chain",
    "mandate",
]
