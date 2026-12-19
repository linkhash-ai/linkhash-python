"""Find the card issuer adapter for a receipt, by the issuer's name on it (`railDetail.issuer`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from lithic import Lithic
    from stripe import StripeClient

    from ._issuer import Issuer


def issuer_for(name: str, client: StripeClient | Lithic) -> Issuer:
    """Return the issuer adapter for an issuer's name, reading through your client.

    Args:
        name: The issuer's name on receipts: `"stripe"` or `"lithic"`.
        client: Your `stripe.StripeClient` or `lithic.Lithic` client.

    Returns:
        The issuer's adapter.

    Raises:
        ValueError: Provo has no adapter for that issuer.
    """
    if name == "stripe":
        from .stripe._issuer import StripeIssuer

        return StripeIssuer(client)
    if name == "lithic":
        from .lithic._issuer import LithicIssuer

        return LithicIssuer(client)
    raise ValueError(f"no card adapter for issuer {name!r}")
