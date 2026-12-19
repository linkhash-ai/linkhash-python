"""A policy service's and a vault's signed output, made in this process for the receipt checks: no service is stood up,
only what verify() reads. PolicyService is an engine for policy(decider=…) that answers as a policy service does, an
allow in enforce mode with a decision token its own key signs, and publishes its keys with their history (jwks());
service_token() is such a service's token for a decision already on a receipt, issued when the test says;
countersigned() adds a vault's settled countersignature to a receipt, signed with the vault's key."""

import base64
import time
import uuid
from datetime import UTC, datetime

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from linkhash.core import canonicalize, fingerprint_of, sha256_hex_prefixed
from linkhash.core.decision_tokens import HEADER, b64

from linkhash.provo import Decision, DecisionRequest, LocalSigner, RecordSigner
from linkhash.provo.spec.tokens import TOKEN_SECONDS, intent_hash


def _when(at: datetime) -> str:
    return at.isoformat().replace("+00:00", "Z")


def jwk(key: Ed25519PublicKey, **status: object) -> dict:
    """One decision key as a policy engine publishes it in its JWKS."""
    x = base64.urlsafe_b64encode(key.public_bytes_raw()).rstrip(b"=").decode()
    return {"kty": "OKP", "crv": "Ed25519", "x": x, "kid": fingerprint_of(key), "use": "decisions", **status}


def service_token(issuer: RecordSigner, decision: dict, receipt: dict, *, issued_at: int) -> str:
    """The issuer's token for decision, on the receipt's intent and offer and for its agent, issued at issued_at
    (Unix seconds) and good for TOKEN_SECONDS."""
    claims = {
        "iss": issuer.fingerprint,
        "decisionId": decision["decisionId"],
        "org": None,
        "intentHash": intent_hash(receipt["intent"], receipt["offer"]),
        "agentFp": receipt["agent"]["keyFingerprint"],
        "policyId": decision["policyId"],
        "policyVer": decision["policyVersion"],
        "kind": decision["kind"],
        "iat": issued_at,
        "exp": issued_at + TOKEN_SECONDS,
        "jti": uuid.uuid4().hex,
    }
    signing_input = f"{b64(canonicalize(HEADER))}.{b64(canonicalize(claims))}".encode("ascii")
    return f"{signing_input.decode('ascii')}.{b64(issuer.sign(signing_input))}"


class PolicyService:
    """A policy service's decisions, signed here: every payment allowed, in enforce mode, under policy_id."""

    def __init__(self, agent: LocalSigner, policy_id: str = "acme/research") -> None:
        self.agent, self.policy_id = agent, policy_id
        self.keys: list[tuple[Ed25519PrivateKey, dict]] = [(Ed25519PrivateKey.generate(), {"status": "active"})]

    def public_key(self) -> Ed25519PublicKey:
        return self.keys[-1][0].public_key()

    def decide(self, request: DecisionRequest) -> Decision:
        key = self.keys[-1][0]
        decision_id = "dec_" + uuid.uuid4().hex
        iat = int(time.time())
        claims = {
            "iss": fingerprint_of(key.public_key()),
            "decisionId": decision_id,
            "org": None,
            "intentHash": intent_hash(request.intent, request.offer),
            "agentFp": self.agent.fingerprint,
            "policyId": self.policy_id,
            "policyVer": 1,
            "kind": "allow",
            "iat": iat,
            "exp": iat + TOKEN_SECONDS,
            "jti": uuid.uuid4().hex,
        }
        signing_input = f"{b64(canonicalize(HEADER))}.{b64(canonicalize(claims))}"
        token = f"{signing_input}.{b64(key.sign(signing_input.encode('ascii')))}"
        return Decision(
            "allow",
            (),
            policy_version=1,
            policy_mode="enforce",
            decision_id=decision_id,
            token=token,
            policy_id=self.policy_id,
        )

    def replace_key(self, leaked_from: datetime | None = None) -> None:
        """A new key signs from now on; the one before is retired now (and leaked from leaked_from, if given)."""
        old, _ = self.keys[-1]
        retired = {"status": "retired", "retiredAt": _when(datetime.now(UTC))}
        if leaked_from is not None:
            retired["leakedFrom"] = _when(leaked_from)
        self.keys[-1] = (old, retired)
        self.keys.append((Ed25519PrivateKey.generate(), {"status": "active"}))

    def jwks(self) -> dict:
        """Every decision key it has had, with its history, as its JWKS publishes them."""
        return {"keys": [jwk(key.public_key(), **status) for key, status in self.keys]}


class Vault:
    """A vault's identity key, and its settled countersignature on a receipt, signed here."""

    def __init__(self, vault_id: str = "vault-1") -> None:
        self.vault_id, self.identity = vault_id, Ed25519PrivateKey.generate()

    @property
    def public_key(self) -> str:
        return self.identity.public_key().public_bytes_raw().hex()

    def countersigned(self, receipt: dict) -> dict:
        """The receipt, with this vault's settled countersignature (over its hash, for its enforced allow) beside it."""
        [decision_id] = [d["decisionId"] for d in receipt["verdict"]["decisions"] if d.get("policyMode") == "enforce"]
        statement = {
            "v": "vault-countersignature/1",
            "type": "vault.settled",
            "by": self.vault_id,
            "decisionId": decision_id,
            "receiptHash": receipt["receiptHash"],
            "keyFingerprint": fingerprint_of(self.identity.public_key()),
            "at": _when(datetime.now(UTC)),
        }
        signature = "ed25519:" + self.identity.sign(sha256_hex_prefixed(canonicalize(statement)).encode()).hex()
        found = {"statement": statement, "signature": signature}
        return {**receipt, "countersignatures": [*receipt.get("countersignatures", ()), found]}
