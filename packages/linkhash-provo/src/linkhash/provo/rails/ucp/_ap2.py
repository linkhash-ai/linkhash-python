"""UCP's AP2 mandates extension: check the business's signature on a checkout, and write the two mandates sent
at complete."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from linkhash.core.canonical import canonicalize

from ..._adapters._install import pip
from ..._adapters.block._deciding import adeciding, deciding
from ..._adapters.block._errors import MandateViolation
from ..._adapters.block._receipts import fiat
from ..._adapters.block._refusing import refusal
from ..._adapters.block._state import claim, current
from ._common import ATTACHMENT, RAIL, MerchantAuthorizationInvalid, _b64url, _payee, _total, _unb64url

if TYPE_CHECKING:
    from collections.abc import Generator

    import httpx

    from ..._adapters.picking._marks import McpSession

# A business's public keys: its profile's keys[] (a list of JWK dicts), one JWK, or {kid: JWK}
type BusinessKeys = list[dict] | dict

# UCP's rule: a checkout's merchant_authorization names one of these (its alg), and the key that signed it (its kid)
ALGS = ("ES256", "ES384", "ES512")


def require_sdk(where: str) -> None:
    """Raise ImportError, saying what to install, when AP2's SDK (which checks the business's signature) is missing."""
    try:
        import ap2.sdk.jwt_helper  # noqa: F401
    except ImportError as e:
        raise ImportError(f"{where} needs AP2's SDK, which checks the business's signature: {pip('ap2')}") from e


def checkout_jwt(checkout: dict) -> str:
    """Return the business-signed checkout as a compact JWT, as AP2's mandates carry it.

    The checkout's `ap2.merchant_authorization` is a detached JWS. This puts the checkout back in as its payload:
    the checkout without its `ap2` member, in its canonical JSON (RFC 8785) form.

    Args:
        checkout: The checkout as the business returned it.

    Returns:
        The JWT, `header.payload.signature`.

    Raises:
        ValueError: The checkout has no detached `ap2.merchant_authorization`.
    """
    auth = (checkout.get("ap2") or {}).get("merchant_authorization") if isinstance(checkout.get("ap2"), dict) else None
    if not isinstance(auth, str) or auth.count(".") != 2 or auth.split(".")[1]:
        raise ValueError("the checkout has no ap2.merchant_authorization (a detached JWS, header..signature)")
    header, _, signature = auth.split(".")
    payload = _b64url(canonicalize({k: v for k, v in checkout.items() if k != "ap2"}, allow_floats=True))
    return f"{header}.{payload}.{signature}"


def verify_merchant_authorization(checkout: dict, business_keys: BusinessKeys) -> str | None:
    """Check the business's signature on a checkout (`ap2.merchant_authorization`) against its keys.

    The signature must use an algorithm UCP allows (ES256, ES384 or ES512) and the key its header names.

    Args:
        checkout: The checkout as the business returned it.
        business_keys: The business's public keys: its profile's `keys[]` (a list of JWK dicts), one JWK, or
            `{kid: JWK}`.

    Returns:
        The key id that signed it, or None when the header names none.

    Raises:
        MerchantAuthorizationInvalid: The signature doesn't verify.
        ImportError: AP2's SDK, which checks the signature, is not installed.
    """
    require_sdk("ucp.verify_merchant_authorization")
    keys = _keys(business_keys)
    if not _verified(checkout, keys):
        raise MerchantAuthorizationInvalid("merchant_authorization_invalid: the business's signature didn't verify")
    return _jws_header(checkout["ap2"]["merchant_authorization"]).get("kid")


def mandates(
    client: httpx.Client | httpx.AsyncClient | McpSession, checkout: dict, *, credential_provider: str
) -> dict:
    """Decide a signed checkout under the user's mandates, and write the two mandates UCP sends at complete.

    Call it inside a `payment()` block, itself inside an AP2 `mandate()` block opened with an open checkout mandate,
    before the payment token is asked for (AP2's order). The policies `client` was attached with decide first, then
    the user's mandate. Both mandates are bound to the checkout's hash. Hand the payment mandate to your credential
    provider, which checks it before it issues the payment token that carries it. Put the checkout mandate in
    complete's `ap2.checkout_mandate`.

    This waits for the policies' answer. On an event loop, await `amandates()` instead.

    Args:
        client: The client or MCP session you attached (`attach()` or `attach_mcp()`).
        checkout: The signed checkout the business returned.
        credential_provider: Your credential provider's id: the payment mandate's audience. The checkout mandate
            is for the business.

    Returns:
        `{"checkout_mandate": ..., "payment_mandate": ...}`.

    Raises:
        PolicyBlocked: A policy said no. Nothing is written or sent.
        MandateViolation: The user's mandate said no. Nothing is written or sent.
        MerchantAuthorizationInvalid: The business's signature doesn't verify.
        TypeError: `client` wasn't attached, or `credential_provider` is empty.
        RuntimeError: Not called inside `payment()` inside an AP2 `mandate()` block.
        ValueError: The checkout has no total or isn't signed, or the payment was already decided without the
            mandate.
    """
    return deciding(_mandating(client, checkout, credential_provider))


async def amandates(
    client: httpx.Client | httpx.AsyncClient | McpSession, checkout: dict, *, credential_provider: str
) -> dict:
    """Do what `mandates()` does, awaiting each policy's engine instead of blocking the event loop.

    Same checks, same result, same errors as `mandates()`. Use it with an async client or an MCP session.

    Args:
        client: The client or MCP session you attached (`attach()` or `attach_mcp()`).
        checkout: The signed checkout the business returned.
        credential_provider: Your credential provider's id: the payment mandate's audience.

    Returns:
        `{"checkout_mandate": ..., "payment_mandate": ...}`.
    """
    return await adeciding(_mandating(client, checkout, credential_provider))


def _mandating(
    client: httpx.Client | httpx.AsyncClient | McpSession, checkout: dict, credential_provider: str
) -> Generator[Any, Any, dict]:
    """The steps of `mandates()`: yields the arguments for `authorize()` and is sent its answer."""
    a = getattr(client, ATTACHMENT, None)
    if a is None:
        raise TypeError("pass the client you attached (ucp.attach or ucp.attach_mcp)")
    if not isinstance(credential_provider, str) or not credential_provider:
        raise TypeError("credential_provider: your credential provider's id, whom the payment mandate is for (AP2)")
    state = current()
    if state is None or not state.mandates:
        raise RuntimeError("mandates() runs inside payment(), inside an AP2 mandate() block")
    a.saw_checkout(state, checkout, state.ucp.session_url)
    a.check_authorization(state, checkout.get("id"), None)
    jwt = checkout_jwt(checkout)
    total = _total(checkout)
    if total is None or not checkout.get("currency"):
        raise ValueError("the checkout has no total")
    a.bind_transaction(state)
    state.mandate_for = credential_provider  # the payment mandate's audience (AP2: the credential provider's)
    amount = fiat(total, checkout["currency"])
    if state.authorized is not None and not state.mandate_ref:  # decided already, without the mandate
        raise ValueError(
            "ucp.mandates() decides this payment with the user's mandate: call it before the payment token is "
            "asked for, and before complete"
        )
    from ._receipt import decided_terms

    to, offer = decided_terms(state, None, checkout.get("id"))
    refused = yield (
        (state, amount),
        {
            "rail": RAIL,
            "signer": a.signer,
            "asker": a,
            "to": to,
            "offer": offer,
            "instrument": {"id": RAIL, "type": RAIL},
            "mandated": True,  # UCP's AP2 extension carries the user's mandate: it decides after the policies
            **_payee(state.ucp.session or {}),
        },
    )
    if refused:
        a.deny(state, checkout.get("id"), None, refused)
        raise refusal(state)
    m = state.mandate  # the one that counts the checkout's currency
    assert m is not None  # set as it decided
    try:
        checkout_mandate = m.close_checkout(jwt)
    except MandateViolation as e:
        a.deny(state, checkout.get("id"), None, str(e))
        raise
    claim(state, a)
    return {"checkout_mandate": checkout_mandate, "payment_mandate": state.mandate_token}


def _jws_header(jws: str) -> dict:
    try:
        header = json.loads(_unb64url(jws.split(".")[0]))
    except (ValueError, IndexError):
        return {}
    return header if isinstance(header, dict) else {}


def _keys(business_keys: BusinessKeys | None) -> dict:
    """Return `{kid: JWK dict}` from a profile's `keys[]`, one JWK, or a dict of them."""
    if not business_keys:
        return {}
    if isinstance(business_keys, dict) and "kty" not in business_keys:
        return {str(k): v for k, v in business_keys.items()}
    keys = business_keys if isinstance(business_keys, list) else [business_keys]
    return {str(k.get("kid")): k for k in keys if isinstance(k, dict)}


def _verified(checkout: dict, keys: dict) -> bool:
    """Whether `ap2.merchant_authorization` is the business's signature over the checkout.

    Checked by AP2's SDK (`verify_jwt`) on `checkout_jwt(checkout)`, with the key the header names and an algorithm
    in `ALGS`. Called only with keys given; `attach()` makes sure AP2's SDK is installed then."""
    from ap2.sdk.jwt_helper import verify_jwt
    from jwcrypto.common import JWException
    from jwcrypto.jwk import JWK

    try:
        jwt = checkout_jwt(checkout)
    except ValueError:
        return False
    header = _jws_header(jwt)
    jwk = keys.get(str(header.get("kid")))
    if jwk is None or header.get("alg") not in ALGS:
        return False
    try:
        verify_jwt(jwt, JWK(**jwk))
    except (JWException, ValueError, TypeError, KeyError):
        return False
    return True
