"""A policy engine, by its address, as the decider of a policy for payments (what `policy(url=...)` makes).

decide() puts the payment to the engine as the payments domain's action (its rail, intent and offer), done with the
instrument as its capability. The engine decides it and signs its verdict. The caller sends the payment and proves who
it is: it names no policy and reports no spending. The engine is told nothing of how a payment ended: record() does
nothing. What is payments' is the action, and its hash: the intent and offer's, as the receipt carries them.

Three things can come back, and they are not the same:
- a verdict (allow, deny or ask), signed: returned as the library's Decision;
- the engine couldn't answer: EngineUnavailable. Ask again with the same idempotency key;
- the integration is wrong: IntegrationError. Fix its configuration.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from linkhash.core.engine_key_history import EngineKeyHistory
from linkhash.core.errors import PolicyServiceError
from linkhash.core.services.protocol import Engine, EngineConnection
from linkhash.core.services.protocol import asked as asked_by_id
from linkhash.core.services.protocol import wait_for_answer as wait_by_id

from ...spec.tokens import intent_hash
from .._policy import Decision, DecisionRequest
from ._named import named

DOMAIN = "payments"  # the policy engine's domain for payments: its verdicts must be for it


@dataclass(frozen=True)
class Verdict(Decision):
    """The engine's verdict as the library's `Decision`, with the engine's signed token whatever its kind.

    Attributes:
        signed: The engine's token, there on a quote too, whose decision carries none (`token`).
        approval: On an ask, `{"askId", "approvers", "count", "expiresAt"}`, as the engine gave it.
    """

    signed: str | None = None
    approval: dict | None = None


class RemoteEngine:
    """A policy engine as a policy's decider for payments, and what became of its asks.

    Args:
        instance: This agent's instance at the engine.
        instrument: What pays, as the engine names it: its id, or for a wallet `{"address", "network"}`;
            or a function of the request that returns either (one engine, several instruments). It is the payment's
            capability.
    """

    def __init__(
        self, instance: EngineConnection, *, instrument: str | dict | Callable[[DecisionRequest], str | dict] | None
    ) -> None:
        self.instance, self.instrument = instance, instrument
        self.engine = Engine(instance, domain=DOMAIN)

    @property
    def policy_id(self) -> str:
        """The id of the policy that decides this agent's payments: its group's. Asks the engine if it hasn't
        said yet (the instance enrols then)."""
        return self.engine.policy_id

    @property
    def known_policy_id(self) -> str | None:
        """The same, as the engine last said it, without asking: None before it has."""
        return self.engine.known_policy_id

    # ---- the engine interface ------------------------------------------------------------

    def decide(self, request: DecisionRequest) -> Decision:
        """Put the payment to the engine, and return its checked verdict.

        Args:
            request: The payment, as the policy asks about it.
        """
        hashed = intent_hash(request.intent, request.offer)
        answer, claims = self.engine.evaluate(**self._action(request, hashed))
        return _verdict(request, hashed, answer, claims)

    async def adecide(self, request: DecisionRequest) -> Decision:
        """Put the payment to the engine as `decide()` does, without holding the event loop.

        Args:
            request: The payment, as the policy asks about it.
        """
        hashed = intent_hash(request.intent, request.offer)
        answer, claims = await self.engine.aevaluate(**self._action(request, hashed))
        return _verdict(request, hashed, answer, claims)

    def _action(self, request: DecisionRequest, hashed: str) -> dict:
        """The payment as the engine is asked about it: the payments domain's action, done with its instrument."""
        return {
            "capability": self.instrument(request) if callable(self.instrument) else self.instrument,
            "action": {"rail": str(request.rail), "intent": request.intent, "offer": request.offer},
            "action_hash": hashed,
            "idempotency_key": request.idempotency_key,
            "dry_run": bool(request.quote),
        }

    def record(self, receipts: object) -> None:
        """Do nothing: the engine never sees a receipt, and counts what it approved.

        Args:
            receipts: The block's receipts.
        """
        return None

    # ---- what became of an ask ---------------------------------------------------------

    def asked(self, about: object, wait: float = 0) -> dict:
        """Return what became of an ask: `{"askId", "state", "expiresAt"}`.

        Args:
            about: The ApprovalRequired, its payment, the verdict, or the decision's or the ask's id.
            wait: How many seconds the engine may hold the call for a person's answer (60 at most).
        """
        return asked_by_id(self.instance, named(about), wait)

    def wait_for_answer(self, about: object, timeout: float) -> str:
        """Wait for a person's answer, `timeout` seconds at most, and return the ask's state then.

        On "approved", run the payment again: the engine decides it as approved, and that is when it is paid.

        Args:
            about: What `asked()` takes.
            timeout: The most seconds to wait.
        """
        return wait_by_id(self.instance, named(about), timeout)

    def decision_keys(self) -> EngineKeyHistory:
        """Return every key the engine has signed its verdicts with, retired ones too, each with its history.

        For `verify(receipts, [agent_key], policy_service_keys=keys)`.
        """
        return self.engine.decision_keys()


def _verdict(request: DecisionRequest, hashed: str, answer: dict, claims: dict) -> Verdict:
    """The engine's answer as the library's Decision, once its token is for this payment."""
    # A receipt checks the token by its intentHash : the payments domain's name for the action's hash.
    if claims.get("intentHash") != hashed:
        raise PolicyServiceError("the decision token's intentHash isn't this payment's")
    # What the token doesn't sign is read only once it is of the kind the protocol says: anything else is no verdict
    reasons, approval = answer.get("reasons") or [], answer.get("approval")
    if not isinstance(reasons, list) or not all(isinstance(reason, str) for reason in reasons):
        raise PolicyServiceError("the engine's verdict gives its reasons as something other than a list of sentences")
    if approval is not None and not isinstance(approval, dict):
        raise PolicyServiceError("the engine's verdict gives its approval as something other than an object")
    # The engine signs every verdict, and the receipt keeps its token whatever it decided: a refusal or an ask is
    # then the engine's own word. A quote pays nothing, so it carries none: the payment that follows is put to
    # the engine again.
    return Verdict(
        answer["kind"],
        tuple(reasons),
        policy_version=answer.get("policyVersion"),
        policy_mode=answer["policyMode"],
        decision_id=answer["decisionId"],
        token=None if request.quote else answer["token"],
        policy_id=answer.get("policyId"),
        signed=answer["token"],
        approval=approval,
    )
