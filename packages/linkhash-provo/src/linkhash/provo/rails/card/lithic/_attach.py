"""Attach Lithic cards to Provo, resolve a pending card payment, and read refunds and disputes."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import TYPE_CHECKING

from ...._internal._caps import caps
from .._cards import Cards
from .._money_back import money_back_with
from .._resolve import resolve_with
from ._issuer import LithicIssuer

if TYPE_CHECKING:
    from collections.abc import Iterable

    from linkhash.core.signing import RecordSigner
    from lithic import Lithic

    from ...._internal._caps import Cap
    from ...._internal._money_back import MoneyBack
    from ...._internal._policy import Policies
    from ....spec.receipt import Receipt


def attach(
    signer: RecordSigner,
    lithic_client: Lithic,
    *,
    policy: Policies,
    issuing: bool = False,
    account: str | None = None,
    max_amount_per_payment: Mapping[str, str | Decimal] | Cap | None = None,
) -> Cards:
    """Attach your Lithic client so purchases paid with its cards get signed receipts.

    By default Provo only reads the card and its transactions. With `issuing=True`, `Cards.issue()` and `Cards.use()`
    also write through your client.

    Args:
        signer: The key that signs the receipts.
        lithic_client: Your `lithic.Lithic` client.
        policy: What decides every purchase: what `provo.policy()` returned, a list of policies in the order they
            decide, or `provo.NO_POLICY`. Required.
        issuing: Let Provo issue cards and set their limits through your client.
        account: The account token new cards go to. Without one, your program's default account. Only with
            `issuing=True`.
        max_amount_per_payment: The card rail's own cap per payment, as `{currency: amount}`.

    Returns:
        The attached `Cards`.

    Raises:
        TypeError: `lithic_client` isn't a `lithic.Lithic`, or `account` is given without `issuing=True`.
    """
    if not (hasattr(lithic_client, "cards") and hasattr(lithic_client, "transactions")):
        raise TypeError("pass a lithic.Lithic client")
    if not issuing and account is not None:
        raise TypeError("account= is for issuing cards: give issuing=True with it")
    return Cards(
        signer,
        LithicIssuer(lithic_client, issuing=issuing, account=account),
        caps(max_amount_per_payment),
        policy=policy,
    )


def resolve(
    receipt: Receipt | dict, *, prev_hash: str | None, signer: RecordSigner, lithic_client: Lithic
) -> Receipt | None:
    """Read a pending card payment's transactions again from Lithic.

    Never pays again, and leaves the card as it is.

    Args:
        receipt: The pending card receipt.
        prev_hash: The hash of your newest receipt; the new receipt is linked after it.
        signer: The key that signed the pending receipt; it signs the new one.
        lithic_client: Your `lithic.Lithic` client.

    Returns:
        A new receipt that resolves the pending one if the payment is final now (cleared, declined, voided or
        expired), else None.

    Raises:
        ValueError: The receipt was edited, wasn't signed by `signer`, records no card, or names only some of its
            charges (linkhash-provo 0.1.0 cut a long list).
    """
    return resolve_with(LithicIssuer(lithic_client), receipt, prev_hash=prev_hash, signer=signer)


def money_back(
    receipt: Receipt | dict, *, receipts: Iterable[Receipt | dict], lithic_client: Lithic
) -> list[MoneyBack]:
    """Read the refunds and disputes on a settled card payment from Lithic.

    Read-only: refunds and disputes don't go through Provo, so they get no receipt. `provo.check_refunds()` asks every
    rail at once.

    Args:
        receipt: The settled card receipt.
        receipts: Your chain. Lithic doesn't link a refund to its purchase, so refunds are matched against it.
        lithic_client: Your `lithic.Lithic` client.

    Returns:
        One `provo.MoneyBack` per refund and dispute.

    Raises:
        ValueError: The receipt isn't a settled card payment, records no card, or names only some of its charges
            (linkhash-provo 0.1.0 cut a long list).
    """
    return money_back_with(LithicIssuer(lithic_client), receipt, receipts)
