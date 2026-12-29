"""Stripe Issuing as a card issuer: its cards and authorizations, read (and optionally written) through your client."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ...._internal._header_key import header_key
from ....spec.outcome import ErrorCode
from .._common import CardView, Charge, _get, charge_ids

if TYPE_CHECKING:
    from collections.abc import Sequence

# Stripe's spending-limit intervals; the smallest limit is the most one purchase can charge.
INTERVALS = ("per_authorization", "daily", "weekly", "monthly", "yearly", "all_time")

# Why the issuer declined (Stripe's request_history[].reason), as outcome vocabulary codes. Reasons not listed stay
# counterparty_rejected, the vocabulary's default, on purpose: suspected_fraud, not_allowed, webhook_declined and
# webhook_error are the issuer's or your program's own decision; card_active and webhook_approved are approvals.
DECLINES = {
    "insufficient_funds": ErrorCode.INSUFFICIENT_FUNDS,
    "spending_controls": ErrorCode.LIMIT_EXCEEDED,
    # Stripe's issuing program limits. Its API reference calls this name deprecated (replaced by spending_controls)
    # and stripe-python 17.0.0 doesn't declare it, but Stripe's test mode still sends it
    "authorization_controls": ErrorCode.LIMIT_EXCEEDED,
    "network_fallback": ErrorCode.RAIL_UNAVAILABLE,  # Stripe timed out or erred answering the card network
    "stripe_internal_error": ErrorCode.RAIL_UNAVAILABLE,
    "webhook_timeout": ErrorCode.TIMEOUT,  # your real-time authorization webhook didn't answer in time
    "card_inactive": ErrorCode.CREDENTIAL_EXPIRED,
    "card_canceled": ErrorCode.CREDENTIAL_EXPIRED,
    "card_expired": ErrorCode.CREDENTIAL_EXPIRED,
    "verification_failed": ErrorCode.CREDENTIAL_INVALID,
    "cardholder_verification_required": ErrorCode.CREDENTIAL_INVALID,
    "insecure_authorization_method": ErrorCode.CREDENTIAL_INVALID,
    "pin_blocked": ErrorCode.CREDENTIAL_INVALID,
    "account_disabled": ErrorCode.CREDENTIAL_INVALID,
    "cardholder_inactive": ErrorCode.CREDENTIAL_INVALID,
    "cardholder_blocked": ErrorCode.CREDENTIAL_INVALID,
}


# stripe-python's errors, by class name: a refused API key (rail_not_configured), and Stripe unavailable
REFUSED_KEY = frozenset({"AuthenticationError", "PermissionError"})
UNAVAILABLE = frozenset({"APIConnectionError", "RateLimitError", "APIError"})


class StripeIssuer:
    """Stripe Issuing as a card issuer, read through your `stripe.StripeClient`.

    `attach()` makes one. Stripe Issuing can't lock a card to a merchant on the card itself.

    Args:
        client: Your `stripe.StripeClient`.
        cardholder: The Issuing cardholder id new cards go to. None when Provo doesn't issue cards.
        financial_account: The financial account new cards spend from, on accounts that use one.
    """

    name, label, read_lag = "stripe", "Stripe", 0.0
    refused_key, unavailable = REFUSED_KEY, UNAVAILABLE
    # Stripe's rule: Issuing locks no card to a merchant on the card; a program's real-time authorizations can
    lock_hint = "Stripe Issuing locks no card to a merchant: decline the others in your real-time authorizations."

    def __init__(self, client: Any, *, cardholder: str | None = None, financial_account: str | None = None) -> None:
        self.stripe, self.holder, self.financial_account = client, cardholder, financial_account

    def check_card_id(self, card_id: str) -> None:
        """Raise ValueError unless `card_id` is one of this issuer's card ids.

        Args:
            card_id: The issuer's id for the card.
        """
        if not (isinstance(card_id, str) and card_id.startswith("ic_")):
            raise ValueError('card_id must be a Stripe Issuing card id ("ic_...")')

    def check_issue(self, currency: str, categories: Sequence[str] | None) -> None:
        """Raise ValueError if this issuer can't issue or limit a card in this currency or to these categories.

        Args:
            currency: The card's currency.
            categories: The merchant categories the card would be limited to, if any.
        """
        return None

    def card(self, card_id: str) -> CardView:
        """Read a card, with what it's locked to.

        Args:
            card_id: The issuer's id for the card.

        Returns:
            The card.
        """
        return _card(self.stripe.v1.issuing.cards.retrieve(card_id))

    def charges(self, card_id: str, since: int | None) -> list[Charge]:
        """Read the merchants' charges on a card, oldest first.

        Issuers time a charge to the second and list the newest first, so this is their list reversed: of two charges in
        the same second, the later one stays last.

        Args:
            card_id: The issuer's id for the card.
            since: Unix seconds; only charges made since then. None for all of them.

        Returns:
            The charges.
        """
        params: dict = {"card": card_id, "limit": 100}
        if since is not None:
            params["created"] = {"gte": since}
        listed = self.stripe.v1.issuing.authorizations.list(params=params)  # newest first, to the second
        return [charge_of(a) for a in reversed(list(listed.auto_paging_iter()))]

    def charge(self, charge_id: str) -> Charge:
        """Read one charge again.

        Args:
            charge_id: The issuer's id for the charge.

        Returns:
            The charge.
        """
        return charge_of(self.stripe.v1.issuing.authorizations.retrieve(charge_id))

    def create(
        self, *, minor: int, currency: str, categories: Sequence[str] | None, key: str, locks: dict | None = None
    ) -> CardView:
        """Issue a new virtual card limited to `minor` in all.

        Args:
            minor: The card's limit in all, in minor units of `currency`.
            currency: The card's currency, in lower case.
            categories: The merchant categories the card may pay, if given.
            key: An idempotency key: the same key gets the same card.
            locks: Further locks: `single_use` (the card cancels itself after its first payment)
                and `countries` (the merchant countries it may be spent in).

        Returns:
            The new card.
        """
        locks = locks or {}
        controls: dict = {"spending_limits": [{"amount": minor, "interval": "all_time"}]}
        if categories:
            controls["allowed_categories"] = list(categories)
        if locks.get("countries"):
            controls["allowed_merchant_countries"] = list(locks["countries"])
        lifecycle = {"lifecycle_controls": {"cancel_after": {"payment_count": 1}}} if locks.get("single_use") else {}
        card = self.stripe.v1.issuing.cards.create(
            params={
                "cardholder": self.holder,
                "currency": currency,
                "type": "virtual",
                "status": "active",
                "spending_controls": controls,
                **lifecycle,
                "metadata": {"provo_idempotency_key": key[:500]},
                **({"financial_account_v2": self.financial_account} if self.financial_account else {}),
            },
            options={"idempotency_key": f"provo-card:{header_key(key)}"[:255]},
        )
        return _card(card)

    def limit_to(self, card_id: str, *, minor: int, categories: Sequence[str] | None) -> CardView:
        """Limit a card to at most `minor` per charge (and to `categories`, if given), and make it active.

        Args:
            card_id: The issuer's id for the card.
            minor: The most per charge, in minor units of the card's currency.
            categories: The merchant categories the card may pay, if given.

        Returns:
            The card as it is now.
        """
        controls: dict = {"spending_limits": [{"amount": minor, "interval": "per_authorization"}]}
        if categories:
            controls["allowed_categories"] = list(categories)
        return _card(
            self.stripe.v1.issuing.cards.update(card_id, params={"status": "active", "spending_controls": controls})
        )

    def reveal(self, card_id: str) -> tuple[str | None, str | None]:
        """Read a card's number and CVC, for the agent's checkout.

        Args:
            card_id: The issuer's id for the card.

        Returns:
            `(number, cvc)`, each None if the issuer didn't give it.
        """
        full = self.stripe.v1.issuing.cards.retrieve(card_id, params={"expand": ["number", "cvc"]})
        return getattr(full, "number", None), getattr(full, "cvc", None)

    def close(self, card_id: str) -> None:
        """Cancel a card for good.

        Args:
            card_id: The issuer's id for the card.
        """
        self.stripe.v1.issuing.cards.update(card_id, params={"status": "canceled"})

    def _transactions(self, settled: dict) -> list:
        """Read the Issuing transactions of every charge a settled receipt names, once for both its refunds and its
        disputes."""
        ids = charge_ids(settled.get("railDetail") or {})[0] or [settled["railReference"]]
        if getattr(self, "_read", (None,))[0] != ids:
            read = [self.stripe.v1.issuing.authorizations.retrieve(i) for i in ids]
            self._read = (ids, [t for a in read for t in _get(a, "transactions") or []])
        return self._read[1]

    def refunds(self, settled: dict, receipts: list[dict]) -> list[tuple[str, int]]:
        """Read the merchants' refunds of a settled receipt's charges.

        Stripe lists them on each authorization itself, as Issuing transactions of type `refund`.

        Args:
            settled: The settled receipt, as a dict.
            receipts: Not used: Stripe links each refund to its authorization.

        Returns:
            `(reference, minor)` for each refund.
        """
        return [
            (_get(t, "id"), abs(int(_get(t, "amount") or 0)))
            for t in self._transactions(settled)
            if _get(t, "type") == "refund"
        ]

    def disputes(self, settled: dict) -> list[tuple[str, str, int | None]]:
        """Read the disputes (chargebacks) on a settled receipt's charges.

        Stripe disputes a capture, not the authorization, so this reads each capture's disputes.

        Args:
            settled: The settled receipt, as a dict.

        Returns:
            `(reference, state, minor)` for each dispute. The state is `"open"`, `"won"` or `"lost"` (lost or expired).
        """
        out = []
        for t in self._transactions(settled):
            if _get(t, "type") != "capture":
                continue
            listed = self.stripe.v1.issuing.disputes.list(params={"transaction": _get(t, "id"), "limit": 100})
            for x in listed.auto_paging_iter():
                status = _get(x, "status")
                out.append((_get(x, "id"), DISPUTE_STATES.get(status, "open"), _get(x, "amount")))
        return out


DISPUTE_STATES = {"unsubmitted": "open", "submitted": "open", "won": "won", "lost": "lost", "expired": "lost"}


def _card(card: Any) -> CardView:
    controls = _get(card, "spending_controls") or {}
    limits = [
        int(_get(x, "amount"))
        for x in (_get(controls, "spending_limits") or [])
        if _get(x, "interval") in INTERVALS and not (_get(x, "categories") or [])
    ]
    holder = _get(card, "cardholder")
    holder = holder if isinstance(holder, str) or holder is None else _get(holder, "id")
    status = _get(card, "status")
    payments = _get(_get(_get(card, "lifecycle_controls"), "cancel_after"), "payment_count")
    return CardView(
        id=_get(card, "id"),
        last4=_get(card, "last4"),
        exp_month=_get(card, "exp_month"),
        exp_year=_get(card, "exp_year"),
        active=status == "active",
        state=str(status),
        currency=str(_get(card, "currency") or "").lower() or None,
        limit_minor=min(limits) if limits else None,
        categories=list(_get(controls, "allowed_categories") or []),
        holder=holder,
        single_use=payments == 1,  # canceled after its first payment
        narrowed=any(_get(controls, name) for name in NARROWING),
    )


# the spending controls that narrow where a card pays: its merchant categories and countries
NARROWING = ("allowed_categories", "blocked_categories", "allowed_merchant_countries", "blocked_merchant_countries")


def charge_of(a: Any) -> Charge:
    """Return a Stripe Issuing authorization as the card rail's `Charge`.

    Args:
        a: The authorization, as Stripe's API returns it.
    """
    approved = bool(_get(a, "approved"))
    status = _get(a, "status")
    reason = None
    if not approved:
        history = _get(a, "request_history") or []
        reason = _get(history[-1], "reason") if history else None
    captures = [t for t in (_get(a, "transactions") or []) if _get(t, "type") == "capture"]
    merchant = _get(a, "merchant_data") or {}
    return Charge(
        id=_get(a, "id"),
        created=int(_get(a, "created") or 0),
        approved=approved,
        state="pending" if status == "pending" else "released" if status in ("reversed", "expired") else "closed",
        issuer_status=status,
        decline_reason=reason,
        decline_code=DECLINES.get(reason or "", ErrorCode.COUNTERPARTY_REJECTED) if not approved else None,
        captured_minor=sum(abs(int(_get(t, "amount") or 0)) for t in captures) if captures else None,
        capture_ids=[str(_get(t, "id")) for t in captures],
        currency=_get(a, "currency"),
        merchant_name=_get(merchant, "name"),
        merchant_category=_get(merchant, "category"),
        merchant_network_id=_get(merchant, "network_id"),
    )
