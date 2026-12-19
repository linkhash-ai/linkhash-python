"""Resolve a pending card payment (authorized, not yet captured) by reading it again from its issuer."""

from __future__ import annotations

from typing import TYPE_CHECKING

from linkhash.core.times import parse_rfc3339

from ..._adapters._policy import NO_POLICY
from ..._adapters.block._receipts import check_own_receipt, resolving_receipt
from ...spec.receipt import Receipt, allowed_detail, as_dict
from ._cards import Cards
from ._common import RAIL, RAIL_DETAIL_KEYS, log
from ._outcome import charges_outcome

if TYPE_CHECKING:
    from linkhash.core.signing import RecordSigner

    from ._issuer import Issuer


def resolve_with(
    issuer: Issuer, receipt: Receipt | dict, *, prev_hash: str | None, signer: RecordSigner
) -> Receipt | None:
    """Read a pending card payment's charges again from its issuer.

    The charges read are the ones the receipt recorded or, if nobody had charged the card yet, those made since the
    payment began. Never pays again, and leaves the card as it is.

    Args:
        issuer: The issuer's adapter.
        receipt: The pending card receipt.
        prev_hash: The hash of your newest receipt; the new receipt is linked after it.
        signer: The key that signed the pending receipt; it signs the new one.

    Returns:
        A new receipt that resolves the pending one (section 3.3 of the receipt spec,
        specs/provo-receipt-format.md) if the payment is final now, else None.

    Raises:
        ValueError: The receipt was edited, wasn't signed by `signer`, or records no card.
    """
    d = as_dict(receipt)
    check_own_receipt(d, signer)
    if d["outcome"]["status"] != "pending":
        return None
    x = d.get("railDetail") or {}
    if not x.get("cardId"):
        raise ValueError("this receipt records no card to read")
    remember = getattr(issuer, "remember", None)  # an issuer through a vault reads under the receipt's approval
    if remember is not None:
        remember(d)
    ids = [i for i in str(x.get("authorizationIds") or "").split(",") if i]
    if ids:  # the ones this receipt recorded: later purchases on the card aren't this one
        try:
            charges = [issuer.charge(i) for i in ids]
        except Exception:
            log.exception("couldn't read authorizations %s", ids)
            return None
    else:
        # From when the purchase began: an earlier charge is another purchase's. A charge from a later purchase on
        # the same card can't be told apart, so resolve this one before using the card again.
        submitted = (d.get("timestamps") or {}).get("railSubmittedAt")
        since = int(parse_rfc3339(submitted).timestamp()) if submitted else None
        charges = Cards(signer, issuer, policy=NO_POLICY).charges_since(x["cardId"], since=since)
    if charges is None:
        return None
    detail: dict = {}
    outcome = charges_outcome(charges, x.get("currency"), detail, keep_open=True)
    if not outcome.is_terminal:
        return None
    kept, _ = allowed_detail(detail, RAIL_DETAIL_KEYS)
    kept.pop("rail", None)
    return resolving_receipt(d, outcome, rail=RAIL, via="issuer_query", prev_hash=prev_hash, signer=signer, detail=kept)
