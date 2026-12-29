"""The `Issuer` protocol: what the card rail asks of a card issuer's adapter, the only part each issuer writes."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from ._common import CardView, Charge

if TYPE_CHECKING:
    from collections.abc import Sequence


class Issuer(Protocol):
    """A card issuer, read through the developer's own client for it.

    Implement this to add an issuer. Each method that reads raises if the issuer can't be read.

    Attributes:
        name: The issuer's name on receipts (`railDetail.issuer`), for example `"stripe"`.
        label: The issuer's name for messages, for example `"Stripe"`.
        lock_hint: How to lock one of its cards to a merchant, for the warning when an unlocked card is handed over.
        read_lag: Seconds the issuer may take to list a new charge. The receipt waits that long when it finds none.
        refused_key: The SDK's exception class names for a refused API key.
        unavailable: The SDK's exception class names for an issuer that is down.
    """

    name: str
    label: str
    lock_hint: str
    read_lag: float
    refused_key: frozenset
    unavailable: frozenset

    @property
    def holder(self) -> str | None:
        """The holder new cards are issued to, or None when `create()` isn't available."""
        ...

    def check_card_id(self, card_id: str) -> None:
        """Raise ValueError unless `card_id` is one of this issuer's card ids.

        Args:
            card_id: The issuer's id for the card.
        """
        ...

    def card(self, card_id: str) -> CardView:
        """Read a card, with what it's locked to.

        Args:
            card_id: The issuer's id for the card.

        Returns:
            The card.
        """
        ...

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
        ...

    def charge(self, charge_id: str) -> Charge:
        """Read one charge again.

        Args:
            charge_id: The issuer's id for the charge.

        Returns:
            The charge.
        """
        ...

    def check_issue(self, currency: str, categories: Sequence[str] | None) -> None:
        """Raise ValueError if this issuer can't issue or limit a card in this currency or to these categories.

        Args:
            currency: The card's currency.
            categories: The merchant categories the card would be limited to, if any.
        """
        ...

    def create(self, *, minor: int, currency: str, categories: Sequence[str] | None, key: str) -> CardView:
        """Issue a new virtual card limited to `minor` in all.

        Args:
            minor: The card's limit in all, in minor units of `currency`.
            currency: The card's currency, in lower case.
            categories: The merchant categories the card may pay, if given.
            key: An idempotency key: the same key gets the same card.

        Returns:
            The new card.
        """
        ...

    def limit_to(self, card_id: str, *, minor: int, categories: Sequence[str] | None) -> CardView:
        """Limit a card to at most `minor` per charge (and to `categories`, if given), and make it active.

        Args:
            card_id: The issuer's id for the card.
            minor: The most per charge, in minor units of the card's currency.
            categories: The merchant categories the card may pay, if given.

        Returns:
            The card as it is now.
        """
        ...

    def reveal(self, card_id: str) -> tuple[str | None, str | None]:
        """Read a card's number and CVC, for the agent's checkout.

        Args:
            card_id: The issuer's id for the card.

        Returns:
            `(number, cvc)`, each None if the issuer didn't give it.
        """
        ...

    def close(self, card_id: str) -> None:
        """Cancel a card for good.

        Args:
            card_id: The issuer's id for the card.
        """
        ...

    def refunds(self, settled: dict, receipts: list[dict]) -> list[tuple[str, int]]:
        """Read the merchant's refunds of a settled receipt's charges.

        Args:
            settled: The settled receipt, as a dict.
            receipts: Your chain, for issuers that don't link a refund to its charge.

        Returns:
            `(reference, minor)` for each refund.
        """
        ...

    def disputes(self, settled: dict) -> list[tuple[str, str, int | None]]:
        """Read the disputes (chargebacks) on a settled receipt's charges.

        Args:
            settled: The settled receipt, as a dict.

        Returns:
            `(reference, state, minor)` for each dispute. The state is `"open"`, `"won"` or `"lost"` (lost, withdrawn or
            expired).
        """
        ...
