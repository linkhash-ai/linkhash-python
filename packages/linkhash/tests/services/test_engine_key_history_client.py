"""The engine client's decision keys: the engine's /v1/jwks read as the library reads a key history (the rule a token
is held to is the library's, and tested there)."""

import base64
from datetime import UTC, datetime

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from linkhash.core.engine_key_history import EngineKeyHistory
from linkhash.core.errors import PolicyServiceError
from linkhash.core.services import Instance
from linkhash.core.services.protocol import Engine
from linkhash.core.signing import fingerprint_of

OLD, LEAKED, NOW = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
IDENTITY = {"jwt": "a.b.c", "expiresAt": 4_000_000_000, "instanceFp": "x", "group": "g", "agent": "a",
            "policyId": "p", "certifiedUntil": "2096-01-01T00:00:00Z"}  # fmt: skip
RETIRED_AT = datetime(2026, 12, 1, 12, 0, 30, tzinfo=UTC)
T = int(RETIRED_AT.timestamp())  # the retirement, in seconds since 1970


def jwk(key: Ed25519PrivateKey, **more) -> dict:
    """One key as the engine's /v1/jwks publishes it."""
    public = key.public_key()
    x = base64.urlsafe_b64encode(public.public_bytes_raw()).rstrip(b"=").decode()
    return {"kty": "OKP", "crv": "Ed25519", "x": x, "kid": fingerprint_of(public), "use": "decisions", **more}


def published() -> dict:
    """The engine's keys: one retired, one that leaked, the active one, and an instances key (another use)."""
    return {
        "keys": [
            jwk(OLD, status="retired", retiredAt="2026-12-01T12:00:30Z"),
            jwk(LEAKED, status="retired", retiredAt="2026-12-02T00:00:00Z", leakedFrom="2026-12-01T18:00:00Z"),
            jwk(NOW, status="active"),
            {**jwk(Ed25519PrivateKey.generate(), status="active"), "use": "instances"},
        ]
    }


def kid(key: Ed25519PrivateKey) -> str:
    return fingerprint_of(key.public_key())


def test_the_service_client_s_decision_keys_are_its_history(tmp_path):
    """decision_keys() gives every decision key with its history, still {kid: public key} for those who read it so. A
    key the engine publishes that can't be read is said so."""
    answer = {"jwks": published()}

    def engine(method, path, data, headers):
        if path == "/v1/instances/challenge":
            return 200, {"challenge": "c"}
        if path == "/v1/jwks":
            return 200, answer["jwks"]
        return 200, IDENTITY

    client = Engine(Instance("https://policy.example.com", key_file=tmp_path / "i.json", send=engine))
    keys = client.decision_keys()
    assert isinstance(keys, EngineKeyHistory) and set(keys) == {kid(OLD), kid(LEAKED), kid(NOW)}
    assert keys.refuses_token(kid(OLD), T - 1, T + 59) is None and keys.refuses_token(kid(LEAKED), T, T + 1)
    answer["jwks"] = {"keys": [jwk(OLD, status="retired")]}
    with pytest.raises(PolicyServiceError, match="published a key that can't be read"):
        client.decision_keys()
