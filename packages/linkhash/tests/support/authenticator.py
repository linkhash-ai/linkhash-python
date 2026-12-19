"""A stand-in for a device that holds a passkey: it answers a sign-in or signing request as a real authenticator
does, with authenticator data, the browser's client data, and a signature over both."""

import hashlib
import json

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from linkhash.core import assertion_text
from linkhash.core.webauthn import b64url


class Authenticator:
    def __init__(self, origin: str = "https://policy.example.com", algorithm: str = "p256"):
        self.origin = origin
        self._key = ec.generate_private_key(ec.SECP256R1()) if algorithm == "p256" else Ed25519PrivateKey.generate()

    def public_key(self):
        return self._key.public_key()

    def sign(
        self,
        text: str,
        *,
        verified: bool = True,
        present: bool = True,
        kind: str = "webauthn.get",
        origin: str | None = None,
        site: str | None = None,
        cross_origin: object = False,
    ) -> str:
        """A passkey's signature over text. The switches make the answers a real device or browser wouldn't."""
        origin = origin or self.origin
        host = site or origin.split("://", 1)[1].split(":")[0]
        flags = (0x01 if present else 0) | (0x04 if verified else 0)
        authenticator_data = hashlib.sha256(host.encode()).digest() + bytes([flags]) + (7).to_bytes(4, "big")
        client = {"type": kind, "challenge": b64url(text.encode()), "origin": origin, "crossOrigin": cross_origin}
        if cross_origin is None:  # a browser that leaves it out
            del client["crossOrigin"]
        client_data = json.dumps(client).encode()
        signed = authenticator_data + hashlib.sha256(client_data).digest()
        raw = (
            self._key.sign(signed, ec.ECDSA(hashes.SHA256()))
            if isinstance(self._key, ec.EllipticCurvePrivateKey)
            else self._key.sign(signed)
        )
        return assertion_text(authenticator_data, client_data, raw)
