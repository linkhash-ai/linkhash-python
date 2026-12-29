"""Attach Stripe Issuing cards to Provo, resolve a pending card payment, and read refunds and disputes."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import TYPE_CHECKING

from ...._internal._caps import caps
from ....spec.receipt import as_dict
from .._cards import Cards
from .._money_back import money_back_with
from .._resolve import resolve_with
from ._issuer import StripeIssuer

if TYPE_CHECKING:
    from collections.abc import Iterable

    from linkhash.core.signing import RecordSigner
    from stripe import StripeClient

    from ...._internal._caps import Cap
    from ...._internal._money_back import MoneyBack
    from ...._internal._policy import Policies
    from ....spec.receipt import Receipt


def attach(
    signer: RecordSigner,
    stripe_client: StripeClient,
    *,
    policy: Policies,
    issuing: bool = False,
    cardholder: str | None = None,
    financial_account: str | None = None,
    max_amount_per_payment: Mapping[str, str | Decimal] | Cap | None = None,
) -> Cards:
    """Attach your Stripe client so purchases paid with Issuing cards get signed receipts.

    By default your agent issues and manages its cards and tells Provo which one pays with `Cards.paying_with()`.
    Provo then only reads the card and its authorizations, so a restricted key with read access to Issuing is enough.
    With `issuing=True`, Provo can also issue a card per purchase (`Cards.issue()`) or set a card's limit for each
    purchase (`Cards.use()`), which needs a key that can write to Issuing.

    Args:
        signer: The key that signs the receipts.
        stripe_client: Your `stripe.StripeClient`.
        policy: What decides every purchase: what `provo.policy()` returned, a list of policies in the order they
            decide, or `provo.NO_POLICY`. Required.
        issuing: Let Provo issue cards and set their limits through your client.
        cardholder: The Issuing cardholder id (`"ich_..."`) new cards go to. Required with `issuing=True`.
        financial_account: The Stripe financial account (`"fa_..."`) cards spend from, on accounts that use one.
            Only with `issuing=True`.
        max_amount_per_payment: The card rail's own cap per payment, as `{currency: amount}`, for example
            `{"USD": "100"}`. A card that could charge more, or in a currency the cap doesn't name, is refused
            (`policy_blocked`) before it's used.

    Returns:
        The attached `Cards`.

    Raises:
        TypeError: `stripe_client` isn't a `stripe.StripeClient`, or `cardholder` or `financial_account` is given
            without `issuing=True`.
        ValueError: `issuing=True` without a valid `cardholder`.
    """
    if not issuing and (cardholder is not None or financial_account is not None):
        raise TypeError("cardholder= and financial_account= are for issuing cards: give issuing=True with them")
    if issuing and not (isinstance(cardholder, str) and cardholder.startswith("ich_")):
        raise ValueError('issuing=True needs cardholder, a Stripe Issuing cardholder id ("ich_...")')
    if not hasattr(stripe_client, "v1"):
        raise TypeError("pass a stripe.StripeClient")
    issuer = StripeIssuer(stripe_client, cardholder=cardholder, financial_account=financial_account)
    return Cards(signer, issuer, caps(max_amount_per_payment), policy=policy)


def resolve(
    receipt: Receipt | dict, *, prev_hash: str | None, signer: RecordSigner, stripe_client: StripeClient
) -> Receipt | None:
    """Read a pending card payment's authorizations again from Stripe.

    Never pays again, and leaves the card as it is.

    Args:
        receipt: The pending card receipt.
        prev_hash: The hash of your newest receipt; the new receipt is linked after it.
        signer: The key that signed the pending receipt; it signs the new one.
        stripe_client: Your `stripe.StripeClient`.

    Returns:
        A new receipt that resolves the pending one if the payment is final now (captured, declined or released),
        else None.

    Raises:
        ValueError: The receipt was edited, wasn't signed by `signer`, records no card, or names only some of its
            charges (linkhash-provo 0.1.0 cut a long list).
    """
    holder = (as_dict(receipt).get("railDetail") or {}).get("cardholder")
    return resolve_with(StripeIssuer(stripe_client, cardholder=holder), receipt, prev_hash=prev_hash, signer=signer)


def money_back(
    receipt: Receipt | dict, *, receipts: Iterable[Receipt | dict], stripe_client: StripeClient
) -> list[MoneyBack]:
    """Read the refunds and disputes on a settled card payment from Stripe.

    Read-only: refunds and disputes don't go through Provo, so they get no receipt. `provo.check_refunds()` asks every
    rail at once.

    Args:
        receipt: The settled card receipt.
        receipts: Your chain.
        stripe_client: Your `stripe.StripeClient`.

    Returns:
        One `provo.MoneyBack` per refund and dispute.

    Raises:
        ValueError: The receipt isn't a settled card payment, records no card, or names only some of its charges
            (linkhash-provo 0.1.0 cut a long list).
    """
    return money_back_with(StripeIssuer(stripe_client), receipt, receipts)
