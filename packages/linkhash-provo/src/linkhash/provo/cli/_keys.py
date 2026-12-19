"""The keys the command is given: agents' receipt keys, policy services' decision keys, vaults' identity keys and
mandate issuers' keys.
"""

import json
from collections.abc import Iterable
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from linkhash.core.engine_key_history import engine_key_history
from linkhash.core.pem import load_public_key
from linkhash.core.signing import fingerprint_of
from linkhash.core.vault import vault_key_history

from ._files import read_text


def public_keys(paths: Iterable[str] | None) -> dict:
    """{fingerprint: key} for each PEM file. Raises ValueError with a plain message."""
    keys = {}
    for p in paths or []:
        k = load_public_key(p)
        keys[fingerprint_of(k)] = k
    return keys


def agents_keys(given: Iterable[str] | None) -> list:
    """What verify takes for --receipt-signer-key: each option an agent's keys, a key alone or its keys in order
    (OLD.pub,NEW.pub: a key that was replaced, then the one that replaced it)."""
    agents = []
    for one in given or []:
        keys = list(public_keys([path for path in one.split(",") if path]).values())
        agents.append(keys if len(keys) > 1 else keys[0] if keys else [])
    return agents


def policy_service_key(given: str) -> Ed25519PublicKey | dict:
    """A --policy-service-key: a decision key as PEM, or the engine's key history, its /v1/jwks answer in a JSON
    file."""
    text = read_text(given, "the policy service's key")
    if not text.startswith("{"):
        return next(iter(public_keys([given]).values()))
    try:
        jwks = json.loads(text)
        found = engine_key_history(jwks)
    except ValueError as e:
        raise ValueError(f"--policy-service-key {given[:80]}: not an engine's /v1/jwks ({e})") from None
    if not found:
        raise ValueError(
            f'--policy-service-key {given[:80]}: no decision key in it (keys of use "decisions"), so the policy '
            "service check would be off"
        )
    return jwks


def vault_key(given: str) -> str | dict:
    """A --vault-key: a vault's identity key in hex, or its key history, read from the JSON file named."""
    try:
        if len(bytes.fromhex(given)) == 32:
            return given
    except ValueError:
        pass
    path = Path(given)
    if not path.is_file():
        raise ValueError(
            f"--vault-key {given[:80]} isn't a vault's identity key (64 hex characters), nor a file of its key history"
        )
    try:
        history = json.loads(path.read_text(encoding="utf-8"))
        vault_key_history(history)
    except OSError as e:
        raise ValueError(f"can't read the vault's key history ({given[:80]}): {e.strerror or e}") from e
    except ValueError as e:
        raise ValueError(f"--vault-key {given[:80]}: not a vault's key history ({e})") from None
    return history


def issuer_keys(paths: list[str]) -> list:
    """The mandate issuers' keys, each file a JWKS or a JWK."""
    try:
        from jwcrypto.jwk import JWK, JWKSet
    except ImportError as e:
        raise ValueError(f"checking mandates needs the AP2 SDK (see the developer guide, docs/mandates.md): {e}") from e
    keys = []
    for path in paths:
        raw = read_text(path, "the issuer keys")
        try:
            keys.append(JWKSet.from_json(raw) if '"keys"' in raw else JWK.from_json(raw))
        except Exception as e:
            raise ValueError(f"{path} isn't a JWKS or a JWK") from e
    return keys
