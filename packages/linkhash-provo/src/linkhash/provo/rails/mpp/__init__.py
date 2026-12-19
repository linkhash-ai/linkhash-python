"""The MPP (Machine Payments Protocol) rail: pay through pympp and get a signed receipt per payment.

`attach()` wraps your pympp client methods in an `httpx.AsyncClient`. `session()` and `session_transport()` do the
same for Tempo payment channels. `resolve()` and `resolve_session()` read the chain later to settle open receipts,
and `MPPChecks` adds MPP's own checks to `provo.verify()`.

    from mpp.methods.tempo import client as tempo
    from linkhash.provo import LocalSigner, payment
    from linkhash.provo.rails.mpp import attach

    http = attach(LocalSigner(agent_seed), [tempo.charge(account=account)], policy=limits)
    with payment(agent_name="trip-agent", idempotency_key="trip-opt-1", prev_hash=last_hash) as p:
        await http.get(url)
    last_hash = p.receipt.receipt_hash
"""

from ._attach import OrderChallenges, attach
from ._checks import MPPChecks
from ._conformance import pov_outcome  # the outcome vocabulary's conformance mapping
from ._quote import aquote
from ._resolve import MPPConfig, resolve, resolve_session
from ._session import session, session_transport

__all__ = [
    "MPPChecks",
    "MPPConfig",
    "OrderChallenges",
    "aquote",
    "attach",
    "pov_outcome",
    "resolve",
    "resolve_session",
    "session",
    "session_transport",
]
