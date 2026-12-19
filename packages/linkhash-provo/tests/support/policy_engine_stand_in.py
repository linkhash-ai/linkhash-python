"""A stand-in policy engine: the core's stand-in of the protocol (service_stand_ins.engine), deciding payments.
What policy(url=…) and the library's policy engine client talk to in tests.

    engine = PolicyEngine(receipt_key=SIGNER)
    limits = policy(url=engine.url, enrollment_token=engine.token(), instance_key=tmp_path / "instance.json",
                    instrument="research-wallet")
    ...
    engine.close()

A payment is the action {rail, intent, offer}, done with an instrument as its capability; its hash is the intent and
offer's, and an ask is tied to its intent (without its mandate) and rail, not to its offer. Its rules, each a switch:
limit (refuse a payment over it), ask_over (ask a person about a payment over it), and the core stand-in's refuse. Its
tokens name the agent's receipt key (agentFp), the payment's intentHash and instrument, and what an allow counts.
approved: each payment it counted, as (decision id, amount, currency).
"""

from decimal import Decimal

from linkhash.core import canonicalize, sha256_hex_prefixed
from service_stand_ins.engine import EngineStandIn, Refused

from linkhash.provo.spec.tokens import intent_hash

WALLET = {"address": "0x00000000000000000000000000000000000000aa", "network": "eip155:84532"}


class PolicyEngine(EngineStandIn):
    """One organisation, one agent group and its one policy, one agent. receipt_key: the agent's receipt signer,
    whose fingerprint the engine's tokens name (agentFp), as an engine has it registered for the group.
    instruments: {id: {"rails": [...], "reference": a wallet's {"address", "network"} or None}}."""

    domain = "payments"

    def __init__(self, *, receipt_key=None, instruments=None, **settings):
        self.receipt_key_fp = receipt_key.fingerprint if receipt_key is not None else None
        self.instruments = instruments or {"research-wallet": {"rails": ["x402"], "reference": dict(WALLET)}}
        self.limit: str | None = None
        self.ask_over: str | None = None
        super().__init__(capabilities=tuple(self.instruments), **settings)

    def check_action(self, action: dict) -> None:
        rail, intent, offer = (action.get(k) for k in ("rail", "intent", "offer"))
        if not isinstance(rail, str) or not rail:
            raise Refused(400, "the action's rail is required", "bad_request")
        if not isinstance(intent, dict) or not (offer is None or isinstance(offer, dict)):
            raise Refused(400, "intent is an object, offer an object or null", "bad_request")

    def action_hash(self, action: dict) -> str:
        return intent_hash(action["intent"], action.get("offer"))

    def bound(self, action: dict) -> str:
        intent = {k: v for k, v in action["intent"].items() if k not in ("mandateRef", "mandate")}
        return sha256_hex_prefixed(canonicalize({"intent": intent, "rail": action["rail"]}))

    def capability_of(self, named, action: dict) -> str:
        found = named if isinstance(named, str) else None
        if isinstance(named, dict):
            found = next((k for k, v in self.instruments.items() if v.get("reference") == named), None)
        if found is None or found not in self.instruments:
            raise Refused(
                403, "the request names an instrument this agent's group may not use", "instrument_not_allowed"
            )
        if action["rail"] not in self.instruments[found]["rails"]:
            raise Refused(
                400, f"the instrument {found} doesn't work on the rail {action['rail']}", "instrument_wrong_rail"
            )
        return found

    def _amount(self, action: dict) -> Decimal:
        return Decimal(str((action["intent"].get("maxMoney") or {}).get("amount", "0")))

    def refused_by_policy(self, action: dict) -> str | None:
        if self.refuse:
            return self.refuse
        if self.limit is not None and self._amount(action) > Decimal(self.limit):
            return "per_payment_cap"
        return None

    def asks_about(self, action: dict) -> bool:
        return self.ask_every or (self.ask_over is not None and self._amount(action) > Decimal(self.ask_over))

    def counted(self, action: dict) -> dict | None:
        money = action["intent"].get("maxMoney") or {}
        return {"amount": format(self._amount(action), "f"), "currency": str(money.get("currency"))}

    def more_claims(self, action: dict, hashed: str, capability: str) -> dict:
        return {"intentHash": hashed, "instrument": capability, "agentFp": self.receipt_key_fp}
