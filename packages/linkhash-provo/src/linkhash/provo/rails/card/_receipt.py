"""From what the payment() block recorded to one signed receipt, whoever issued the card."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from linkhash.core.signing import RecordSigner

from ..._internal.block._receipts import block_receipt
from ..._internal.block._refusing import refused_outcome
from ...spec.receipt import Receipt, allowed_detail
from .._logged import logged
from ._common import CAPTURE_WINDOW, DEBUG_DETAIL_KEYS, ID_LISTS, RAIL, RAIL_DETAIL_KEYS
from ._issuer import Issuer
from ._outcome import _issue_failure, _pending_capture, charges_outcome

if TYPE_CHECKING:
    from ..._internal.block._block_state import BlockState

_ASK_AGAIN = 0.5  # seconds between asks, while an issuer may not list a new charge yet


def terms(req: dict) -> tuple[dict, dict | None]:
    """Return a card purchase's `(intent.to, offer)`: the merchant, and the most it may charge."""
    to = {"name": req.get("merchant")}
    if req.get("merchant_id"):
        to["merchantId"] = req["merchant_id"]
    if req.get("url"):
        to["url"] = req["url"]
    offer = None
    if req.get("max_money"):  # the most this purchase may charge, as in the receipt spec's card example
        offer = {
            "amount": req["max_money"],
            "offerRef": None,
            "expires": None,
            "network": None,  # a card settles on no network of its own: null in the receipt spec
            "payTo": req.get("merchant_id") or req.get("merchant"),
        }
    return to, offer


class _Receipts:
    """The part of `Cards` that writes a block's receipt from what the card adapter recorded."""

    signer: RecordSigner  # set by Cards: its key, its issuer, and the cards paying in an open block (under _lock)
    issuer: Issuer
    _lock: threading.Lock
    _in_use: set

    def charges_since(self, card_id: str, since: int | None = None) -> list | None: ...  # Cards': through its issuer

    def finish_block(self, state: BlockState, error: BaseException | None) -> Receipt | None:
        """Write the block's receipt and free the card for another block.

        Args:
            state: The block's recorded state.
            error: What the block raised, if anything.
        """
        try:
            return self._receipt(state)
        finally:
            with self._lock:
                self._in_use.discard(state.card_reused)
                self._in_use.discard((state.card or {}).get("id"))  # the card is free for another block

    def _block_charges(self, card: dict) -> list | None:
        """Return the charges this block made on the card.

        An issuer that is slow to list a new charge (`read_lag`) is asked again every half second for that long before
        the block counts as uncharged. The wait is a number of asks, so a slow ask lengthens the wait rather than
        shortening it.
        """
        waits = round((getattr(self.issuer, "read_lag", 0) or 0) / _ASK_AGAIN)
        while True:
            charges = self.charges_since(card["id"], since=card.get("since"))
            if charges is not None and card.get("before"):  # a reused card: only what this block made
                charges = [c for c in charges if c.id not in card["before"]]
            if charges != [] or waits == 0:
                return charges
            waits -= 1
            time.sleep(_ASK_AGAIN)

    def _receipt(self, state: BlockState) -> Receipt:
        req = state.card_request or {}
        card = state.card
        detail = {
            "rail": RAIL,
            "issuer": self.issuer.name,
            "cardholder": req.get("cardholder") or self.issuer.holder,
            "currency": req.get("currency"),
            "limitMinor": req.get("limitMinor"),
            "categories": req.get("categories"),
        }
        if card is None:  # refused by a policy, or issuing failed: nothing was paid
            outcome = refused_outcome(state) or _issue_failure(state.card_error, detail, self.issuer)
        else:
            detail.update(cardId=card["id"], last4=card["last4"], reused=card.get("reused"))
            charges = self._block_charges(card)
            if charges is None:  # couldn't read its charges: ask again with resolve()
                outcome = _pending_capture(datetime.now(UTC) + CAPTURE_WINDOW)
            else:
                outcome = charges_outcome(charges, req.get("currency"), detail, keep_open=bool(req.get("keep_open")))
        to, offer = terms(req)
        kept, debug = allowed_detail(detail, RAIL_DETAIL_KEYS, DEBUG_DETAIL_KEYS, id_lists=ID_LISTS)
        max_money = req.get("max_money") if card is not None else None
        return logged(
            block_receipt(
                state,
                self.signer,
                rail=RAIL,
                outcome=outcome,
                to=to,
                max_money=max_money,
                offer=offer,
                rail_detail=kept,
            ),
            debug,
        )
