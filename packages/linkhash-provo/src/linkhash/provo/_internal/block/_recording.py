"""Making a block's receipts from what its rail saw, whatever the seller answered.

The answer is the seller's own, and may be anything: a member of another type, a text too long for a receipt, a total
below zero. When no receipt can be made from it, or the one made wouldn't pass `verify()`'s checks, the payment is
recorded as one whose answer was lost: `settlement_unknown`, with what `resolve()` asks the rail with. Money may have
moved, so a payment that was sent is never left without a receipt, and no seller can put one in a chain that breaks it.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ...spec._rail_checks import every_rail_checks
from ...spec._receipt_type import problem_alone
from ._receipts import countersigned

if TYPE_CHECKING:
    from ...spec.receipt import Receipt
    from ._block_state import BlockOwner, BlockState

log = logging.getLogger("linkhash.provo")

UNREADABLE_ANSWER = "sent; the seller's answer can't be read"


def recorded(owner: BlockOwner, state: BlockState, error: BaseException | None) -> list[Receipt]:
    """Return the block's receipts, oldest first: from the seller's answer, or as if it had been lost.

    Raises what making them raised when nothing was sent, or the rail can't do without the answer."""
    failed: Exception | None = None
    try:
        made = _made(owner, state, error)
        why = next((found for r in made if (found := _wrong(r))), None)
    except Exception as e:
        made, why, failed = [], f"{type(e).__name__}: {e}", e
    if why is None:
        return [countersigned(state, r) for r in made]
    sent = state.sent or bool((state.session or {}).get("steps"))
    for forget in getattr(owner, "forgets", ()) if sent else ():  # its answer first, then its terms
        forget(state)
        state.unreadable = UNREADABLE_ANSWER
        try:
            instead = _made(owner, state, error)
        except Exception:
            log.debug("a payment's receipt couldn't be made without the seller's answer either", exc_info=True)
            continue
        if instead and not any(_wrong(r) for r in instead):
            log.warning("the seller's answer to a payment that was sent can't be read (%s)", why[:300])
            return [countersigned(state, r) for r in instead]
    if failed is not None:
        raise failed
    log.error("a receipt that verify() refuses was made: %s", why[:300])
    return [countersigned(state, r) for r in made]


def _made(owner: BlockOwner, state: BlockState, error: BaseException | None) -> list[Receipt]:
    made = owner.finish_block(state, error)
    return [r for r in (made if isinstance(made, list) else [made]) if r is not None]


def _wrong(receipt: Receipt) -> str | None:
    """Return what `verify()` would find wrong with this receipt on its own, or None. Its signature may still be to
    come, and what spans a chain isn't asked."""
    r = receipt.to_dict()
    found = problem_alone(r)
    if found:
        return found
    detail = r["railDetail"]
    if isinstance(detail, dict) and detail.get("resolvesReceiptId") is not None:
        return "a payment's own receipt resolves no other"
    for checks in every_rail_checks():
        if isinstance(detail, dict) and detail.get("rail") == getattr(checks, "rail", None):
            try:
                return checks.check_receipt(r, detail)  # pyright: ignore[reportAttributeAccessIssue]
            except ImportError:  # a voucher's packages: whoever verifies has them
                return None
    return None
