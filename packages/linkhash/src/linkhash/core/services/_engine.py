"""One action put to a policy engine, and its signed verdict checked:

    engine = Engine(instance, domain="payments")
    answer, claims = engine.evaluate(capability="ops-wallet", action={...}, action_hash=hashed, idempotency_key="k1")

The caller sends the action and proves who it is: it names no policy, and no domain (the engine takes the domain
from the capability). What comes back is the engine's: its token's signature is checked against the key the engine
publishes, and its claims against what was asked, so what a receipt later says of the decision is what the engine
signed.

Three things can come back, and they are not the same:
- a verdict (allow, deny or ask), signed: the engine's answer, returned;
- the engine couldn't answer: EngineUnavailable. Ask again with the same idempotency key;
- the integration is wrong: IntegrationError. Fix its configuration.
"""

from __future__ import annotations

import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from linkhash.core.decision_tokens import read as read_token
from linkhash.core.engine_key_history import EngineKeyHistory, engine_key_history
from linkhash.core.errors import EngineUnavailable, IntegrationError, PolicyServiceError

from ._connection import EngineConnection
from ._on_threads import on_thread

KEYS_SECONDS = 300  # how long the engine's published keys are kept before they're read again
SKEW_SECONDS = 10


class Engine:
    """A policy engine, as one agent's instance puts its actions to it.

    Args:
        instance: This agent's instance at the engine (or what sends for it).
        domain: The domain its verdicts must be for, when known.
    """

    def __init__(self, instance: EngineConnection, *, domain: str | None = None) -> None:
        self.instance, self.domain = instance, domain
        self._keys: dict = {}
        self._every_key = EngineKeyHistory()
        self._keys_at = 0.0

    @property
    def policy_id(self) -> str:
        """The id of the policy that decides this agent's actions: its group's. Asks the engine if it hasn't said
        yet (the instance enrols then)."""
        return self.instance.identity["policyId"]

    @property
    def known_policy_id(self) -> str | None:
        """The same, as the engine last said it, without asking: None before it has."""
        return (self.instance.last_identity or {}).get("policyId")

    def evaluate(
        self, *, capability: str, action: dict, action_hash: str, idempotency_key: str, dry_run: bool = False
    ) -> tuple[dict, dict]:
        """Put one action to the engine, and check its signed verdict.

        Args:
            capability: What the action is done with, as the engine names it.
            action: The action, as its domain defines it.
            action_hash: The hash of the action as the domain binds it.
            idempotency_key: The action's key: the same key is the same action, asked again.
            dry_run: Ask what the engine would decide, without counting it.

        Returns:
            `(the engine's answer, its token's claims)`.

        Raises:
            EngineUnavailable: The engine can't answer now: ask again with the same key.
            IntegrationError: The integration is wrong.
            PolicyServiceError: The answer isn't the engine's signed verdict for this action.
        """
        body = _asked(capability, action, idempotency_key, dry_run)
        status, answer = self.instance.request("POST", "/v1/evaluate", body)
        verdict = _verdict(status, answer)
        return verdict, self.check(verdict, action_hash)

    async def aevaluate(
        self, *, capability: str, action: dict, action_hash: str, idempotency_key: str, dry_run: bool = False
    ) -> tuple[dict, dict]:
        """Put one action to the engine as `evaluate()` does, on a thread, without holding the event loop.

        Args:
            capability: What the action is done with.
            action: The action.
            action_hash: The hash of the action.
            idempotency_key: The action's key.
            dry_run: Ask without counting it.
        """
        return await on_thread(
            self.evaluate,
            capability=capability,
            action=action,
            action_hash=action_hash,
            idempotency_key=idempotency_key,
            dry_run=dry_run,
        )

    def check(self, answer: dict, action_hash: str) -> dict:
        """Check that a verdict is the engine's, and for this action, and return its token's claims.

        Its token's signature is checked against the engine's published key, and its decision, kind, policy,
        instance, domain, action and times against what was asked and answered.

        Args:
            answer: The engine's answer.
            action_hash: The hash of the action asked about.

        Raises:
            PolicyServiceError: It isn't.
        """
        try:
            _, claims, signing_input, signature = read_token(answer.get("token"))
        except ValueError as e:
            raise PolicyServiceError(f"unreadable decision token ({e})") from None
        key = self._key(claims.get("iss"))
        try:
            key.verify(signature, signing_input)
        except InvalidSignature:
            raise PolicyServiceError("the decision token isn't signed by the engine's key") from None
        expected = {
            "decisionId": answer.get("decisionId"),
            "kind": answer.get("kind"),
            "policyMode": answer.get("policyMode"),
            "policyId": answer.get("policyId"),
            "policyVer": answer.get("policyVersion"),
            "instanceFp": self.instance.fingerprint,
            "actionHash": action_hash,
        }
        if self.domain is not None:
            expected["domain"] = self.domain
        for claim, value in expected.items():
            if claim not in claims or claims[claim] != value:
                raise PolicyServiceError(f"the decision token's {claim} isn't this action's")
        if not isinstance(claims.get("exp"), int) or claims["exp"] + SKEW_SECONDS < time.time():
            raise PolicyServiceError("the decision token has expired")
        return claims

    def decision_keys(self) -> EngineKeyHistory:
        """Return every key the engine has signed its verdicts with, retired ones too, as it publishes them.

        Read from `GET /v1/jwks`, each with its history, so a retired key checks only the tokens it issued before its
        retirement and a leaked one none. Whoever checks an agent's receipts takes these from the engine, not from the
        agent: `verify(..., policy_service_keys=keys)`.
        """
        self._read_keys()
        return self._every_key

    def _read_keys(self) -> None:
        self._keep_keys(*self.instance.read("/v1/jwks"))  # the engine publishes its keys to anyone: unsigned

    def _keep_keys(self, status: int, answer: object) -> None:
        if status != 200 or not isinstance(answer, dict):
            raise EngineUnavailable(f"GET /v1/jwks: HTTP {status}")
        listed = answer.get("keys")
        try:
            history = engine_key_history(listed if isinstance(listed, list) else [])
        except ValueError:  # a key with no id, one that isn't an Ed25519 public key, a retired one that says not when
            raise PolicyServiceError("GET /v1/jwks: the engine published a key that can't be read") from None
        # active: what a fresh verdict is checked with; every one, retired too: what its earlier verdicts were signed
        # with, which whoever checks receipts needs (a retired key still checks what it issued before it was retired)
        self._keys = {key.kid: key.key for key in history.history if key.active}
        self._every_key = history
        self._keys_at = time.time()

    def _due(self, issuer: object) -> bool:
        """Whether the engine's keys are to be read before this issuer's is used: unknown here, or the copy is old."""
        return issuer not in self._keys or time.time() - self._keys_at > KEYS_SECONDS

    def _key(self, issuer: object) -> Ed25519PublicKey:
        """The engine's public key for decision tokens, by its fingerprint: read from /v1/jwks, and read again when
        an unknown key signs (the engine rotated) or the copy is old."""
        if self._due(issuer):
            self._read_keys()
        if issuer not in self._keys:
            raise PolicyServiceError("the decision token is signed by a key the engine doesn't publish")
        return self._keys[issuer]


def _asked(capability: str, action: dict, idempotency_key: str, dry_run: bool) -> dict:
    return {"idempotencyKey": idempotency_key, "capability": capability, "dryRun": bool(dry_run), "action": action}


def _verdict(status: int, answer: object) -> dict:
    """The engine's answer to an action put to it, or IntegrationError for what isn't one."""
    if status != 200 or not isinstance(answer, dict):
        detail = (answer or {}).get("error") if isinstance(answer, dict) else None
        raise IntegrationError(f"POST /v1/evaluate: HTTP {status}" + (f" ({detail})" if detail else ""))
    return answer
