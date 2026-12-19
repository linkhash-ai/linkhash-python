"""The payments part of the hosted services' client (specs/linkhash-service-protocol.md): a policy engine as a
payments policy's decider, and helpers that read receipts and chains the way the library does.

It carries no stability promise: any name here may change or go in any release, without notice or a deprecation
period. An agent's code should not depend on it: `policy(url=...)` and `vault(url=...)` make what the rails take.

- The engine, for payments: `RemoteEngine` (a policy's decider), `RemotePolicy` (what `policy(url=...)` makes) and
  `Verdict`. The protocol's generic client is the core's: `linkhash.core.services`.
- Readers of receipts and chains: `resolving_receipt`, `iso_decimals`, `json_rpc` (and its `RpcError`).
"""

from .._adapters._jsonrpc import RpcError, json_rpc
from .._adapters.block._receipts import iso_decimals, resolving_receipt
from .._adapters.services._policy_engine import RemoteEngine, Verdict
from .._adapters.services._remote_policy import RemotePolicy

__all__ = [
    "RemoteEngine",
    "RemotePolicy",
    "RpcError",
    "Verdict",
    "iso_decimals",
    "json_rpc",
    "resolving_receipt",
]
