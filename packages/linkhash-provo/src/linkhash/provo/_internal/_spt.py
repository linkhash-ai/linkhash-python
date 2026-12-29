"""Issue Stripe shared payment tokens (SPTs) from the agent's Stripe account, for the checkout rails.

A shared payment token lets a seller's Stripe profile charge one of the agent's payment methods once, up to an amount,
in one currency, before an expiry (Stripe's Shared Payment Issued Tokens API, in preview). The checkout rails'
credential steps issue one per checkout, after the policies decide its limit. Calls go through stripe-python with a
client of their own and the agent's key, never the checkout's client, using `raw_request()` since the preview API has
no typed method yet.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Protocol, TypeGuard, cast

from ._header_key import header_key
from ._install import pip

if TYPE_CHECKING:
    import stripe

PATH = "/v1/shared_payment/issued_tokens"
VERSION = "2026-09-30.preview"  # the Stripe-Version the issued-token API answers on
TIMEOUT = 30.0


class TokenIssuer(Protocol):
    """Something that issues the token itself in place of the agent's Stripe key, such as a vault that holds the key."""

    def issue(self, fields: dict) -> str:
        """Issue a shared payment token and return its id.

        Args:
            fields: The token request's form fields, as Provo would send them to Stripe with the agent's key.
        """
        ...


def expiry(expires_in: int, *, now: float | None = None) -> tuple[int, str]:
    """Return when a token issued now expires, rounded up to the whole minute, in Unix seconds and as RFC 3339 (UTC).

    Rounding makes a retry within the minute the same request, so Stripe returns the same token. The token lives up
    to a minute longer than asked, never less. `now` is Unix seconds (None for the clock).
    """
    at = math.ceil(((time.time() if now is None else now) + expires_in) / 60) * 60
    return at, rfc3339_of(at)


def rfc3339_of(at: int) -> str:
    """Return a token's expiry, in Unix seconds, as RFC 3339 (UTC)."""
    return datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def idempotency_key(payment_key: str, fields: dict) -> str:
    """Return the token request's Idempotency-Key: a hash of the request, then the payment's own key.

    The same request for the same payment gets the same token back. A different request (another total, a later
    expiry) gets a new key, so Stripe never refuses it for reusing a key. At most 255 characters, Stripe's limit.
    """
    digest = hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()[:16]
    return f"provo-spt:{digest}:{header_key(payment_key)}"[:255]


def params(*, payment_method: str, seller: str, max_minor: int, currency: str, expires_at: int, metadata: dict) -> dict:
    """Return the issue request's parameters, as stripe-python takes them.

    `max_minor` is in the currency's minor units and `expires_at` in Unix seconds. `metadata` (the checkout it is
    for) is shared with the seller.
    """
    return {
        "payment_method": payment_method,
        "seller_details": {"network_business_profile": seller},
        "usage_limits": {"currency": currency.lower(), "max_amount": max_minor, "expires_at": expires_at},
        "shared_metadata": {k: str(v) for k, v in metadata.items()},
    }


def _client(key: str, base_url: str | None, *, sync: bool) -> tuple[stripe.StripeClient, stripe.HTTPXClient]:
    """Return a stripe-python client for the agent's key, on its own httpx client, at Stripe's API or `base_url`."""
    import stripe

    http = stripe.HTTPXClient(timeout=TIMEOUT, allow_sync_methods=sync)
    at = base_url.rstrip("/") if base_url else None
    return stripe.StripeClient(key, http_client=http, base_addresses={"api": at} if at else None), http


def _options(idempotency: str | None) -> dict:
    """Return the request options for `raw_request()`: the preview's Stripe-Version and the Idempotency-Key."""
    return {"stripe_version": VERSION, **({"idempotency_key": idempotency} if idempotency else {})}


def through_vault(key: object) -> TypeGuard[TokenIssuer]:
    """Return whether `key` is a vault that issues the token itself, rather than a Stripe key."""
    return callable(getattr(key, "issue", None))


def issue(key: str | TokenIssuer, fields: dict, idempotency: str | None = None, base_url: str | None = None) -> str:
    """Issue a token and return its id (`spt_...`).

    `key` is the agent's Stripe key or a vault that holds it; `idempotency` the request's Idempotency-Key; and
    `base_url` a Stripe-compatible API in place of Stripe's own.
    """
    if through_vault(key):
        return key.issue(fields)
    client, http = _client(cast("str", key), base_url, sync=True)
    try:
        return _issued(client, client.raw_request("post", PATH, **fields, **_options(idempotency)))
    finally:
        http.close()


async def aissue(
    key: str | TokenIssuer, fields: dict, idempotency: str | None = None, base_url: str | None = None
) -> str:
    """Issue a token from an event loop and return its id (`spt_...`), as `issue()` does."""
    if through_vault(key):
        import asyncio

        return await asyncio.to_thread(key.issue, fields)
    client, http = _client(cast("str", key), base_url, sync=False)
    try:
        return _issued(client, await client.raw_request_async("post", PATH, **fields, **_options(idempotency)))
    finally:
        await http.close_async()


def _issued(client: stripe.StripeClient, response: stripe.StripeResponse) -> str:
    """Return the token's id from Stripe's answer; stripe-python's APIError when it has none."""
    import stripe

    token = client.deserialize(response, api_mode="V1")
    found = str(getattr(token, "id", None) or "")
    if not found.startswith("spt_"):
        raise stripe.APIError("Stripe didn't issue the shared payment token: no token in its answer")
    return found


def check_sdk(where: str) -> None:
    """Raise ImportError, saying what to install, when stripe-python isn't installed."""
    try:
        import stripe  # noqa: F401
    except ImportError as e:
        raise ImportError(f"{where} needs Stripe's SDK: {pip('stripe')}") from e


def check_base_url(base_url: object, where: str) -> None:
    """Check `base_url`: None for Stripe's own API, or an http(s) URL."""
    if base_url is not None and (not isinstance(base_url, str) or not base_url.startswith(("https://", "http://"))):
        raise TypeError(f"{where}: base_url is Stripe's API, http(s), in place of Stripe's own")


def check(
    key: object, payment_method: object, expires_in: object, *, where: str = "issue_shared_payment_token"
) -> None:
    """Raise, before anything is sent, for a credential step set up the wrong way."""
    if not through_vault(key) and (not isinstance(key, str) or not key.startswith(("sk_", "rk_"))):
        raise TypeError(
            f"{where}: key, the agent's Stripe secret or restricted key (sk_... or rk_...), or a vault "
            "that holds it (provo.vault(url=…).stripe_tokens(…))"
        )
    if not isinstance(payment_method, str) or not payment_method.startswith("pm_"):
        raise TypeError(f"{where}: payment_method, a PaymentMethod on the agent's Stripe account (pm_...)")
    if not isinstance(expires_in, int) or isinstance(expires_in, bool) or expires_in <= 0:
        raise TypeError(f"{where}: expires_in, the token's lifetime in seconds, a whole number more than 0")
