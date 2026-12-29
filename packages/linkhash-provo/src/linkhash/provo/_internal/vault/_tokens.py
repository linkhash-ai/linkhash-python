"""Stripe's shared payment tokens, issued by a vault that holds the agent's Stripe key: passed as the key to the
checkout rails' issue_shared_payment_token, so the agent never holds the key.

    step = ucp.issue_shared_payment_token(client, key=keys.stripe_tokens("corp-stripe"), payment_method="pm_…")

The client sends the vault the token's request (its PaymentMethod, the Stripe profile the approved offer names in
offer.stripeProfile, the amount and the expiry) with the engine's approval, and gets back the token.
"""

from __future__ import annotations

import math

from linkhash.core.services.protocol import RemoteVault

from .._spt import rfc3339_of
from ..block._state import current
from ._approval import approved, checked, kept

KIND = "stripe-spt"


def until_the_approval_ends(fields: dict, claims: dict) -> dict:
    """Return the token's request with its expiry no later than the engine's approval, in whole minutes (rounded up),
    as Stripe takes it."""
    limits = fields["usage_limits"]
    expires = min(int(limits["expires_at"]), int(claims["validUntil"]))
    return {**fields, "usage_limits": {**limits, "expires_at": math.ceil(expires / 60) * 60}}


def _expiry_recorded(at: int) -> None:
    """Write the token's own expiry on the block, for its receipt, in place of the one the checkout asked for."""
    state = current()
    if state is None:
        return
    for asked, name in ((state.acp.allowance, "allowanceExpiresAt"), (state.ucp.token, "tokenExpiresAt")):
        if asked is not None:
            asked[name] = rfc3339_of(at)


class VaultStripeTokens:
    """In place of the agent's Stripe key (a TokenIssuer, as the checkout rails take one): issue() has the vault issue
    the token for the payment being decided."""

    def __init__(self, remote: RemoteVault, instrument: str) -> None:
        self.remote, self.instrument = remote, instrument

    def issue(self, fields: dict) -> str:
        token, claims, found = approved()
        fields = until_the_approval_ends(fields, claims)
        _expiry_recorded(fields["usage_limits"]["expires_at"])
        answer = self.remote.authorize(
            {"kind": KIND, "token": token, "intent": found.intent, "offer": found.offer, "fields": fields}, claims
        )
        kept(self.remote, KIND, token, claims, answer)
        # checked before it is sent to the business: the token the vault issued for this approval, or none
        checked(self.remote, KIND, {"fields": fields, "reference": str(answer["token"])})
        return str(answer["token"])
