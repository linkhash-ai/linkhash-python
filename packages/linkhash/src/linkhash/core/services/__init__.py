"""An agent's instance at a hosted policy engine, by the engine's address: its key, its enrollment, and its signed
requests, as specs/linkhash-service-protocol.md defines them.

    instance = Instance("https://policy.example.com", key_file="keys/instance.json", enrollment_token=TOKEN)
    status, answer = instance.request("GET", "/v1/instances/me")

Most code needs none of this by name: a domain's library makes the instance from the engine's address (in payments,
`linkhash.provo.policy(url=...)`). It is here for code that holds the instance itself, or keeps its key in a store of
its own (a KMS, say: `InstanceKeys`).

The rest of the protocol's client (the engine's signed verdicts, asks, the vault, the transport) is
`linkhash.core.services.protocol`, which LinkHash's own services use and which carries no stability promise.
"""

from ._instance import Instance
from ._instance_keys import InstanceKey, InstanceKeys
from ._key_file import KeyFile

__all__ = ["Instance", "InstanceKey", "InstanceKeys", "KeyFile"]
