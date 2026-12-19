"""AP2's SDK: whether it is installed, and verifying mandates and chains of them with it."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from ..._adapters._install import pip

if TYPE_CHECKING:
    from ap2.sdk.mandate import MandateClient
    from ap2.sdk.sdjwt.chain import PublicKeyProvider
    from jwcrypto.jwk import JWK


def require_sdk(where: str) -> None:
    """Raise ImportError, saying what to install, when AP2's SDK is missing.

    The SDK isn't on PyPI, where `ap2` is someone else's package."""
    try:
        import ap2.sdk.mandate  # noqa: F401
    except ImportError as e:
        raise ImportError(f"{where} needs AP2's SDK: {pip('ap2')}") from e


def verified[P](
    client: MandateClient, token: str, key: JWK, payload_type: type[P], what: str = "this AP2 mandate"
) -> P:
    """Return one mandate's payload, verified with `key`.

    Raises:
        ValueError: It doesn't verify: signed with another key, tampered with, or not an SD-JWT at all.
    """
    try:
        verified = client.verify(token=token, key_or_provider=key, payload_type=payload_type)
    except Exception as e:  # whatever AP2's SDK raises for a token it won't take
        raise ValueError(f"{what} doesn't verify with the issuer key given ({type(e).__name__})") from e
    if isinstance(verified, list):  # a chain's hops: AP2 refuses one checked with a single key first
        raise ValueError("an AP2 mandate, not a chain of them")
    return verified.mandate_payload


def hops(client: MandateClient, chain: str, provider: PublicKeyProvider, **checks: Any) -> list[dict]:
    """Return each hop of a chain of mandates (joined by "~~"), verified, its root with the provider's key."""
    hops = client.verify(token=chain, key_or_provider=provider, **checks)
    if not isinstance(hops, list):  # one mandate: AP2 refuses one checked by a key provider first
        raise ValueError("a chain of AP2 mandates, not one")
    return hops


def key_id(token: str) -> str | None:
    import base64

    head = token.split(".")[0]
    try:
        return json.loads(base64.urlsafe_b64decode(head + "=" * (-len(head) % 4))).get("kid")
    except ValueError:
        return None
