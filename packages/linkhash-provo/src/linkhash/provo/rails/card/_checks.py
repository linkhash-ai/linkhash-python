"""The card rail's own receipt checks, for every issuer: `verify(..., checks=[CardChecks()])`."""

from __future__ import annotations

import re

from linkhash.core.parse import dict_at

from ..._adapters.block._checks import RailChecks
from ._common import RAIL

# Each issuer's card ids (railDetail.cardId).
CARD_IDS = {
    "stripe": re.compile(r"ic_\w+"),
    "lithic": re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"),
}


class CardChecks(RailChecks):
    """The card rail's own checks, for `verify(..., checks=[CardChecks()])`.

    Beyond the resolution rule every rail checks, a settled payment's `railReference` must be its card's authorization
    (`railDetail.authorizationId`), and `railDetail.cardId` must be a card id of its issuer. Across every chain, no
    charge may be counted by two purchases. A receipt from an issuer Provo has no adapter for gets only the resolution
    rule and the cross-chain check.
    """

    rail = RAIL

    def check_chains(self, chains: list[list[dict]]) -> tuple[str, str | None] | None:
        """Check that no charge (an authorization) is counted by two purchases.

        A card reused while a purchase on it was still pending, or paying in two processes at once, can make two
        receipts count the same charge. A purchase is a receipt together with the one that resolves it.

        Args:
            chains: Every chain, each a list of receipts in chain order.

        Returns:
            `(what's wrong, the receipt id it shows in)`, or None when every charge is counted once.
        """
        counted: dict[tuple, str | None] = {}  # (card, authorization id) -> the purchase (receiptId) that counts it
        for chain in chains:
            for r in chain:
                detail = dict_at(r, "railDetail")
                if detail.get("rail") != self.rail:
                    continue
                purchase = detail.get("resolvesReceiptId") or r.get("receiptId")
                card, charges = detail.get("cardId"), detail.get("authorizationIds")
                if not isinstance(card, str | None) or not isinstance(charges, str | None):
                    continue  # each receipt's own check refuses it
                for charge in (charges or "").split(","):
                    key = (card, charge)
                    if charge and counted.setdefault(key, purchase) != purchase:
                        twice = f"{counted[key]} and {purchase}"
                        return (
                            f"{self.rail}: charge {charge} on card {key[0]} is counted by two purchases ({twice})",
                            r.get("receiptId"),
                        )
        return None

    def check_receipt(self, r: dict, detail: dict) -> str | None:
        """Check one card receipt's rail details against its issuer's rules.

        Args:
            r: The receipt.
            detail: Its `railDetail`.

        Returns:
            What's wrong, or None.
        """
        for field in ("issuer", "cardId", "authorizationIds"):
            if not isinstance(detail.get(field), str | None):
                return f"railDetail.{field} must be a string"
        issuer = detail.get("issuer")
        if issuer not in CARD_IDS:
            return None
        status = (r.get("outcome") or {}).get("status")
        if status == "settled" and r.get("railReference") != detail.get("authorizationId"):
            return "railReference isn't the card's authorization"
        if detail.get("cardId") is not None and not CARD_IDS[issuer].fullmatch(detail["cardId"]):
            return f"railDetail.cardId isn't a {issuer} card id"
        return None
