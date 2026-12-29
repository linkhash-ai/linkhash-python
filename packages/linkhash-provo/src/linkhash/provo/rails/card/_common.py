"""What every card issuer's adapter shares: the card rail's constants and `railDetail` keys, and the two views an
issuer turns its own objects into, a card (`CardView`) and one charge on it (`Charge`).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from ...spec.outcome import ErrorCode

if TYPE_CHECKING:
    from decimal import Decimal

log = logging.getLogger("linkhash.provo")


RAIL = "card"


CAPTURE_WINDOW = timedelta(days=7)  # how long a pending receipt waits for a capture


RAIL_DETAIL_KEYS = frozenset(
    {
        "rail",
        "issuer",
        "cardId",
        "last4",
        "cardholder",
        "currency",
        "limitMinor",
        "categories",
        "reused",
        "authorizationId",
        "authorizationIds",
        "authorizationStatus",
        "authorizations",
        "approved",
        "declineReason",
        "captureIds",
        "capturedMinor",
        "merchantName",
        "merchantCategory",
        "merchantNetworkId",
        "errorType",
        "errorCode",
        "resolvesReceiptId",
        "resolvesVia",
    }
)


DEBUG_DETAIL_KEYS = frozenset({"errorMessage"})
ID_LISTS = frozenset({"authorizationIds", "captureIds"})  # every charge of a purchase, however many


@dataclass(kw_only=True)
class CardView:
    """A card, as its issuer describes it.

    Attributes:
        id: The issuer's card id.
        last4: The card number's last four digits.
        exp_month: The expiry month.
        exp_year: The expiry year.
        active: Whether the card can be charged now.
        state: The issuer's name for the card's state.
        currency: The card's currency, in lower case, for example `"usd"`.
        limit_minor: The card's smallest spending limit in minor units, the most one purchase can charge. None when it
            has none.
        categories: The merchant categories the card may pay, if limited.
        holder: Who holds the card, by the issuer's own id.
        merchant_locked: The card pays only the merchants it's locked to.
        single_use: The issuer closes the card after one charge.
        narrowed: The card is limited to some merchant categories, countries or merchants.
    """

    id: str
    last4: str | None
    exp_month: int | None
    exp_year: int | None
    active: bool
    state: str
    currency: str | None  # lower case, e.g. "usd"
    limit_minor: int | None
    categories: list[str] = field(default_factory=list)
    holder: str | None = None
    merchant_locked: bool = False
    single_use: bool = False
    narrowed: bool = False


def lock_rank(card: CardView, *, by_limit: bool = True) -> tuple:
    """Return a sort key that puts the most locked card first.

    The order is: locked to a merchant, then single use, then the lowest spending limit (no limit last), then the
    sooner expiry, then narrowed to merchant categories or countries. Which merchant a card is locked to, and whether
    its limit covers the purchase, are the caller's choice; a card that can't pay is declined, on its receipt.

    Args:
        card: The card.
        by_limit: Compare limits by amount. When False, a limit counts only by being there, as when the cards'
            limits are in different currencies (Provo converts nothing).
    """
    expires = (card.exp_year or 9999, card.exp_month or 12)
    unlimited = card.limit_minor is None
    limit = (unlimited, 0 if unlimited or not by_limit else card.limit_minor)
    return (not card.merchant_locked, not card.single_use, limit, expires, not card.narrowed)


@dataclass(kw_only=True)
class Charge:
    """One merchant's attempt on a card (an authorization), as its issuer reports it.

    Attributes:
        id: The issuer's id for the authorization.
        created: When it was made, in Unix seconds.
        approved: Whether the issuer approved it.
        state: `"pending"` (authorized, not captured yet), `"released"` (voided or expired, never captured), or
            `"closed"` (the issuer closed it; a capture may not be listed yet).
        issuer_status: The issuer's own status for it.
        decline_reason: The issuer's reason for a decline.
        decline_code: The outcome vocabulary's error code for the decline.
        captured_minor: What the merchant captured, in minor units, or None when nothing is captured.
        capture_ids: The issuer's ids for the captures.
        currency: The charge's currency.
        merchant_name: The merchant's name, as the card network gives it.
        merchant_category: The merchant's category code.
        merchant_network_id: The merchant's id on the card network.
    """

    id: str
    created: int  # Unix seconds
    approved: bool
    state: str
    issuer_status: str | None = None
    decline_reason: str | None = None
    decline_code: ErrorCode | None = None
    captured_minor: int | None = None
    capture_ids: list[str] = field(default_factory=list)
    currency: str | None = None
    merchant_name: str | None = None
    merchant_category: str | None = None
    merchant_network_id: str | None = None


def charge_ids(detail: dict) -> tuple[list[str], bool]:
    """Return the ids of the charges (authorizations) a purchase's receipt names, and whether those are all of them.

    linkhash-provo 0.1.0 cut the list at 256 characters, through an id: what's left of that id is no charge, so it's
    left out. No whole list is that long: its ids are all of one length, and 257 is a prime number.

    Args:
        detail: The receipt's `railDetail`.
    """
    text = detail.get("authorizationIds") or ""
    ids = [i for i in text.split(",") if i]
    return (ids[:-1], False) if len(text) == 256 else (ids, True)


def charges_named(receipt: dict) -> list[str]:
    """Return the ids of every charge a receipt's purchase made, to read them again from the issuer.

    Args:
        receipt: A card receipt, as a dict.

    Raises:
        ValueError: The receipt records no card, or names only some of its charges.
    """
    detail = receipt.get("railDetail") or {}
    if not detail.get("cardId"):
        raise ValueError("this receipt records no card to read")
    ids, every = charge_ids(detail)
    if not every:
        raise ValueError("this receipt names only some of its charges (linkhash-provo 0.1.0 cut a long list)")
    return ids


def _get(obj: Any, key: str) -> Any:
    """Return a field of an SDK object or a dict, or None, whatever type the issuer's SDK gives."""
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(key)
    try:
        return obj[key]
    except (KeyError, TypeError, IndexError):
        return getattr(obj, key, None)


def _decimal(amount: str) -> Decimal:
    from decimal import Decimal

    return Decimal(amount)
