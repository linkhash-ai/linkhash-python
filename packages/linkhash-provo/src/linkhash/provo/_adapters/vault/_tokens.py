"""Stripe's shared payment tokens, issued by a vault that holds the agent's Stripe key: passed as the key to the
checkout rails' issue_shared_payment_token, so the agent never holds the key.

    step = ucp.issue_shared_payment_token(client, key=keys.stripe_tokens("corp-stripe"), payment_method="pm_…")

The client sends the vault the token's request (its PaymentMethod, the Stripe profile the approved offer names in
offer.stripeProfile, the amount and the expiry) with the engine's approval, and gets back the token.
"""

from __future__ import annotations

from linkhash.core.services.protocol import RemoteVault

from ._approval import approved, checked, kept

KIND = "stripe-spt"


class VaultStripeTokens:
    """In place of the agent's Stripe key (a TokenIssuer, as the checkout rails take one): issue() has the vault issue
    the token for the payment being decided."""

    def __init__(self, remote: RemoteVault, instrument: str) -> None:
        self.remote, self.instrument = remote, instrument

    def issue(self, fields: dict) -> str:
        token, claims, found = approved()
        answer = self.remote.authorize(
            {"kind": KIND, "token": token, "intent": found.intent, "offer": found.offer, "fields": fields}, claims
        )
        kept(self.remote, KIND, token, claims, answer)
        # checked before it is sent to the business: the token the vault issued for this approval, or none
        checked(self.remote, KIND, {"fields": fields, "reference": str(answer["token"])})
        return str(answer["token"])
