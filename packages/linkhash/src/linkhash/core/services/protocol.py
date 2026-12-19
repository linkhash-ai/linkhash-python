"""The client of the hosted services' protocol (specs/linkhash-service-protocol.md), for domain libraries: a policy
engine's signed verdicts, asks, the vault, the transport, and the statements an instance signs.

This module is public for domain libraries to build on. It carries no stability
promise: any name here may change or go in any release, without notice or a deprecation period. An agent's code
should not depend on it: it reaches the services through its domain library (in payments, `policy(url=...)` and
`vault(url=...)`), or holds an instance through `linkhash.core.services`.

- The engine: `Engine` (one action put to it, its signed verdict checked against the keys it publishes), what sends
  for an agent (`EngineConnection`: an `Instance`, or anything with its calls), `answered` (an engine's answer to a
  signed request, read into its error), and what became of an ask (`asked`, `wait_for_answer`).
- The vault: `RemoteVault`, and what it raises: `NotCountersigned`, `OutcomeMismatch`, `OutcomeNotSettledYet`,
  `OutcomeUncheckable`, `ReceiptNotApproved`.
- The transport: `http_sender`, `HttpSender`, `Send`; `PATIENT_SECONDS`, how long a call the engine may hold is waited.
- Statements and signatures: `statement`, `digest`, `sign`, `sign_text`, `public_hex`.

Every decision is the service's, on its server: this client sends what the agent asks, signed as its instance, and
keeps only what checks as the service's signed answer (a verdict against the engine's published keys, a
countersignature against the vault's identity key).
"""

from ._asks import asked, wait_for_answer
from ._connection import EngineConnection
from ._engine import Engine
from ._instance import PATIENT_SECONDS, answered
from ._key_file import public_hex
from ._remote_vault import (
    NotCountersigned,
    OutcomeMismatch,
    OutcomeNotSettledYet,
    OutcomeUncheckable,
    ReceiptNotApproved,
    RemoteVault,
)
from ._statements import digest, sign, sign_text, statement
from ._transport import HttpSender, Send, http_sender

__all__ = [
    "PATIENT_SECONDS",
    "Engine",
    "EngineConnection",
    "HttpSender",
    "NotCountersigned",
    "OutcomeMismatch",
    "OutcomeNotSettledYet",
    "OutcomeUncheckable",
    "ReceiptNotApproved",
    "RemoteVault",
    "Send",
    "answered",
    "asked",
    "digest",
    "http_sender",
    "public_hex",
    "sign",
    "sign_text",
    "statement",
    "wait_for_answer",
]
