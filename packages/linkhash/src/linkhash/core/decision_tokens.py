"""The form of a decision token: the signed, short-lived record of one decision about an action.

A decision token is a compact JWS signed with Ed25519 (EdDSA): base64url header, claims and signature, joined by
dots, with the header and claims as canonical JSON. What the claims say is up to the issuer.
"""

from __future__ import annotations

import base64
import binascii
import re

from .parse import parse_strict

__all__ = [
    "HEADER",
    "b64",
    "read",
    "unb64",
]

HEADER = {"alg": "EdDSA", "typ": "JWT"}


def read(token: object) -> tuple[dict, dict, bytes, bytes]:
    """Split a token into (header, claims, signing input, signature) without checking the signature.

    Raises ValueError if it isn't a well-formed token.

    Args:
        token: The token, as its compact text.
    """
    if not isinstance(token, str) or token.count(".") != 2:
        raise ValueError("a decision token is three base64url parts")
    head, body, sig = token.split(".")
    try:
        header, claims, signature = parse_strict(unb64(head)), parse_strict(unb64(body)), unb64(sig)
    except (ValueError, binascii.Error, UnicodeDecodeError) as e:
        raise ValueError(f"not base64url JSON ({type(e).__name__})") from None
    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise ValueError("its header and claims are JSON objects")
    return header, claims, f"{head}.{body}".encode("ascii"), signature


def b64(data: bytes) -> str:
    """Encode bytes as base64url without padding, as a token's parts are written.

    Args:
        data: The bytes to encode.
    """
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64(text: str) -> bytes:
    """Decode one part of a token. Raises ValueError for anything but unpadded base64url.

    Args:
        text: One part of a token.
    """
    if not isinstance(text, str) or _B64.fullmatch(text) is None:  # checked in C: tokens are read on every payment
        raise ValueError("not base64url")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


_B64 = re.compile(r"[A-Za-z0-9_-]+")
