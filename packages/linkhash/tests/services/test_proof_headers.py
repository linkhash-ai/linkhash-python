"""What proves a request to a vault: the key it names is the key that signed it, even when the key is replaced while
the request is made: between two reads of the store (another holder promotes the next key), or, for a store that gives
a key by its name (a key service's), between naming the key and signing with it."""

import hashlib

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from linkhash.core.errors import EngineUnavailable
from linkhash.core.services import Instance


class ReplacedWhileAsked:
    """A store of the instance's keys whose key is replaced right after it is first read: what another process
    sharing the store does when its replacement lands between two reads."""

    name = "store:instance"

    def __init__(self):
        self.keys, self.reads = [Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()], 0

    def key(self):
        self.reads += 1
        return self.keys[0] if self.reads == 1 else self.keys[1]

    def next_key(self):
        return self.keys[1]

    def has_next(self):
        return True

    def promote(self):
        self.keys = self.keys[1:]


def test_the_key_a_vault_request_names_is_the_key_that_signed_it():
    instance = Instance("https://engine.example", keys=ReplacedWhileAsked(), clock=lambda: 1_700_000_000)
    data = b'{"a": 1}'
    headers = instance.proof_headers("POST", "/v1/check", data)

    named = Ed25519PublicKey.from_public_bytes(bytes.fromhex(headers["X-Linkhash-Instance-Key"]))
    signed = f"linkhash-request\nPOST\n/v1/check\n{headers['X-Linkhash-Timestamp']}\n{hashlib.sha256(data).hexdigest()}"
    assert verifies(named, headers["X-Linkhash-Signature"], signed)


class ByName:
    """A key in a key service, by its name: each use asks the service for the key the name is now."""

    def __init__(self, store):
        self.store = store

    def public_key(self):
        return self.store.now().public_key()

    def sign(self, data: bytes) -> bytes:
        self.store.signing()
        return self.store.now().sign(data)


class NamedReplacedWhileSigning:
    """A store that gives its key by name, with the name moved to the next key as the first `moves` signatures are
    made: what a promotion does when it lands between naming the key and signing with it."""

    name = "service:instance"

    def __init__(self, moves: int = 1):
        self.keys, self.moves = [Ed25519PrivateKey.generate() for _ in range(moves + 1)], moves

    def now(self):
        return self.keys[0]

    def signing(self):
        if self.moves:
            self.moves -= 1
            self.keys = self.keys[1:]

    def key(self):
        return ByName(self)

    def next_key(self):
        return self.keys[-1]

    def has_next(self):
        return len(self.keys) > 1

    def promote(self):
        self.keys = self.keys[1:]


def test_a_key_given_by_name_and_replaced_as_it_signs_is_signed_with_again_before_the_request_goes():
    instance = Instance("https://engine.example", keys=NamedReplacedWhileSigning(), clock=lambda: 1_700_000_000)
    data = b'{"a": 1}'
    headers = instance.proof_headers("POST", "/v1/check", data)

    named = Ed25519PublicKey.from_public_bytes(bytes.fromhex(headers["X-Linkhash-Instance-Key"]))
    signed = f"linkhash-request\nPOST\n/v1/check\n{headers['X-Linkhash-Timestamp']}\n{hashlib.sha256(data).hexdigest()}"
    assert verifies(named, headers["X-Linkhash-Signature"], signed)


def test_a_key_replaced_under_every_try_is_said_and_nothing_is_sent():
    instance = Instance("https://engine.example", keys=NamedReplacedWhileSigning(moves=9), clock=lambda: 1_700_000_000)
    with pytest.raises(EngineUnavailable, match="replaced"):
        instance.proof_headers("POST", "/v1/check", b"{}")


def verifies(key: Ed25519PublicKey, signature: str, text: str) -> bool:
    try:
        key.verify(bytes.fromhex(signature.removeprefix("ed25519:")), text.encode("utf-8"))
    except InvalidSignature:
        return False
    return True
