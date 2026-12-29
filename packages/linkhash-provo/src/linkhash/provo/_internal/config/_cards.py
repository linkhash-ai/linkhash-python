"""The config's card section, and the issuers it names."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ._fields import _CARD, _KEY_FORMS, _LITHIC
from ._keys import _api_key
from ._policy import _caps
from ._reading import _base_url, _only_keys, _table
from ._records import _Issuer

if TYPE_CHECKING:
    from .._caps import Cap
    from ._records import _Stripe


def _card(t: dict) -> Cap | None:
    """The card rail's own settings (card): its cap per payment."""
    _only_keys(t, _CARD, "card")
    return _caps(t, "card")


def _issuers(stripe: _Stripe | None, lithic: object, base: Path) -> list[_Issuer]:
    """The card rail's issuers: Stripe Issuing (stripe.issuing, through the agent's Stripe account), and Lithic
    (lithic)."""
    found = []
    if stripe is not None and stripe.issuing is not None:
        found.append(_Issuer("stripe", stripe.key, dict(stripe.issuing), stripe.base_url))
    if lithic is not None:
        sub = _table(lithic, "lithic")
        _only_keys(sub, _LITHIC, "lithic")
        key = _api_key(sub, "lithic", base, "api_key")
        if key is None:
            raise ValueError(f"lithic.api_key: Lithic's key, {_KEY_FORMS}")
        environment, account = sub.get("environment"), sub.get("account_token")
        issuing = sub.get("can_issue_cards", False)
        if environment not in ("sandbox", "production"):
            raise ValueError('lithic.environment: "sandbox" or "production" (the key works in one of them)')
        if not isinstance(issuing, bool):
            raise ValueError("lithic.can_issue_cards: true lets provo.card(limit=...) issue and limit cards")
        if account is not None and (not isinstance(account, str) or not account):
            raise ValueError("lithic.account_token: the account token new cards go to")
        if account is not None and not issuing:
            raise ValueError("lithic.account_token: set can_issue_cards: true too, to issue cards to this account")
        options = {"environment": environment, "issuing": issuing, "account": account}
        found.append(_Issuer("lithic", key, options, _base_url(sub, "lithic")))
    return found
