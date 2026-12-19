"""Passkey signatures (WebAuthn assertions) over a text, written as one string anyone can check with the public key.

A passkey doesn't sign bare text. The device signs data about the authenticator followed by the SHA-256 of a small
JSON record (the client data) that names the challenge, the site and the kind of operation. So a passkey's signature
over a text has three parts:

    webauthn:<authenticator data>.<client data JSON>.<signature>      each base64url, without padding

Keys are Ed25519 or ECDSA on P-256, the two that devices offer.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
from collections.abc import Collection
from typing import Any
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .parse import parse_strict

__all__ = [
    "PREFIX",
    "PublicKey",
    "assertion_text",
    "b64url",
    "is_assertion",
    "verify_assertion",
]

PREFIX = "webauthn:"
PublicKey = Ed25519PublicKey | ec.EllipticCurvePublicKey
_PRESENT, _VERIFIED = 0x01, 0x04  # authenticator data flags: the person was there; the person was verified
_RP_ID_HASH = slice(0, 32)
_FLAGS = 32
_MIN_AUTHENTICATOR_DATA = 37  # the site's hash, a byte of flags, a 4-byte counter
_B64URL = re.compile(r"[A-Za-z0-9_-]*")


def b64url(data: bytes) -> str:
    """Encode bytes as base64url without padding, as an assertion's parts are written.

    Args:
        data: The bytes to encode.
    """
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64url(text: str) -> bytes:
    """Decode base64url without padding, refusing any other spelling of the same bytes (padding, characters outside
    the alphabet, stray bits at the end), so one assertion has one text."""
    if not _B64URL.fullmatch(text):
        raise ValueError("not base64url without padding")
    data = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    if b64url(data) != text:
        raise ValueError("not the canonical base64url of its bytes")
    return data


def assertion_text(authenticator_data: bytes, client_data: bytes, signature: bytes) -> str:
    """Join the three parts of a passkey's assertion into the one string a statement carries.

    Args:
        authenticator_data: The authenticator data the device returned.
        client_data: The client data JSON, as the bytes the browser returned.
        signature: The device's signature.

    Returns:
        "webauthn:" and the three parts, each base64url without padding, joined by dots.
    """
    return f"{PREFIX}{b64url(authenticator_data)}.{b64url(client_data)}.{b64url(signature)}"


def is_assertion(signature: object) -> bool:
    """Return whether a signature is a passkey's assertion (it starts with "webauthn:") rather than a plain one.

    Args:
        signature: The signature as a statement carries it.
    """
    return isinstance(signature, str) and signature.startswith(PREFIX)


def verify_assertion(public_key: PublicKey, text: str, signature: Any, origins: Collection[str] | None = None) -> bool:
    """Return whether a passkey assertion is this key's signature over a text.

    It is when the client data is a `webauthn.get` assertion whose challenge is the text's UTF-8 bytes, made by the
    site itself and not in another site's frame (`crossOrigin` absent or false), the person was present and verified
    (a fingerprint, a face or a PIN, not presence alone), and the signature verifies. Each part must be base64url as
    `assertion_text()` writes it, without padding: another spelling of the same bytes is refused. With
    `origins`, the client data's origin must also be one of them, and the authenticator data must name that site.
    It never raises.

    Args:
        public_key: The passkey's Ed25519 or P-256 public key.
        text: The text that was signed.
        signature: The assertion, as `assertion_text()` writes it.
        origins: The sites it may have been made on, such as "https://policy.example.com". None skips the site check.

    Returns:
        True if every check passes.
    """
    try:
        if not is_assertion(signature):
            return False
        authenticator_data, client_json, raw = (_unb64url(part) for part in signature[len(PREFIX) :].split("."))
        client = parse_strict(client_json)
        if not isinstance(client, dict) or client.get("type") != "webauthn.get":
            return False
        if client.get("challenge") != b64url(text.encode("utf-8")):
            return False
        if client.get("crossOrigin", False) is not False:  # made in a frame of another site: not this site's
            return False
        if len(authenticator_data) < _MIN_AUTHENTICATOR_DATA:
            return False
        flags = authenticator_data[_FLAGS]
        if not flags & _PRESENT or not flags & _VERIFIED:
            return False
        if origins is not None:
            origin = client.get("origin")
            if not isinstance(origin, str) or origin not in origins:
                return False
            site = hashlib.sha256((urlsplit(origin).hostname or "").encode("utf-8")).digest()
            if authenticator_data[_RP_ID_HASH] != site:
                return False
        signed = authenticator_data + hashlib.sha256(client_json).digest()
        if isinstance(public_key, Ed25519PublicKey):
            public_key.verify(raw, signed)
        elif isinstance(public_key, ec.EllipticCurvePublicKey) and isinstance(public_key.curve, ec.SECP256R1):
            public_key.verify(raw, signed, ec.ECDSA(hashes.SHA256()))
        else:
            return False
        return True
    except (InvalidSignature, ValueError, TypeError, AttributeError, binascii.Error, UnicodeDecodeError):
        return False
