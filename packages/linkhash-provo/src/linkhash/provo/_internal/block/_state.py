"""The open block's state: which policies govern it, whether it has decided, and what it decided.

Kept in context variables, so a block may be open in many threads or tasks at once."""

from __future__ import annotations

import contextvars
import logging
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeGuard

from ...spec.verdicts import combine

if TYPE_CHECKING:
    from collections.abc import Iterator

    from ._block_state import BlockOwner, BlockState


log = logging.getLogger("linkhash.provo")


# What each mandate opened as a block set, and the library's own policy for one call, innermost first, so the
# block's end puts back what was there. A context variable too, since one may be open in many threads or tasks.
_opened: contextvars.ContextVar[tuple] = contextvars.ContextVar("provo_opened", default=())


def open_block(var: contextvars.ContextVar, value: Any) -> None:
    """Set var to value until close_block(). Used to open a mandate as a block and the library's own per-call policy."""
    _opened.set((var.set(value), *_opened.get()))


def close_block() -> None:
    """End the innermost block open_block() opened here: put back what its variable held before."""
    token, *rest = _opened.get()
    token.var.reset(token)
    _opened.set(tuple(rest))


def block_policies(state: BlockState, asker: object = None) -> tuple:
    """Return the policies that decide the block's payment, in the order they decide.

    First the library's own for this call, such as pay(q)'s quoted price. Then those of every attachment that takes
    part: the rail that owns the block, and `asker`, the attachment asking now (a rail that asks before it takes the
    block, or a second client of the same payment). When clients were attached with different policies, all of them
    decide, and a warning says so. A block marked `undecided()` has none."""
    if state.undecided:
        return ()
    known = state.decided_by
    if known is None:
        known = tuple(state.policies)
    for part in (state.owner, asker, state.asker):
        theirs = tuple(getattr(part, "policies", ())) if part is not None else ()
        if part is None or any(part is seen for seen in state.parts):
            continue
        state.parts.append(part)
        more = tuple(p for p in theirs if p not in known)
        if len(state.parts) > 1 and (more or set(theirs) != set(state.parts_policies or ())):
            log.warning(
                "payment %s goes through clients attached with different policies: every one of them decides it "
                "(%s). Attach the clients of one payment with the same policy to say what you mean",
                state.key,
                ", ".join(p.policy_id for p in (*known, *more)) or "one of them with none",
            )
        if state.parts_policies is None:
            state.parts_policies = theirs
        known = (*known, *more)
    state.decided_by = known
    return known


def joins(state: BlockState, asker: object) -> bool:
    """Whether asker, a client of a payment already decided, brings policies that haven't decided it yet.

    If so, a rail that would skip asking again asks once more, for them."""
    heard = state.heard or ()
    return any(not any(p is h for h in heard) for p in getattr(asker, "policies", ()))


_undecided: contextvars.ContextVar[bool] = contextvars.ContextVar("provo_undecided", default=False)


@contextmanager
def undecided() -> Iterator[None]:
    """Make the quotes inside decide nothing, asking no policy.

    For the library's own look at whether a client can pay a merchant's terms, before the payment every policy then
    decides."""
    token = _undecided.set(True)
    try:
        yield
    finally:
        _undecided.reset(token)


def governed(state: BlockState | None, asker: object = None) -> bool:
    """Whether anything decides the block's payment: a policy, the user's AP2 mandates, or its own price ceiling.

    A mandate with no policy refuses the payment, since a mandate never decides alone."""
    return state is not None and bool(block_policies(state, asker) or state.mandates or state.ceiling)


@dataclass(frozen=True, kw_only=True)
class Decided:
    """What was decided about the payment running here, as `provo.decided()` returns it.

    Each field is as the receipt will carry it.

    Attributes:
        verdict: The verdict so far, with every decision and its token (see section 3.8 of the receipt format spec,
            specs/provo-receipt-format.md).
        intent: The payment intent the decisions were made on.
        offer: The merchant's offer the decisions were made on.
    """

    verdict: dict | None
    intent: dict | None
    offer: dict | None


_state: contextvars.ContextVar[BlockState | None] = contextvars.ContextVar("provo_payment_state", default=None)


def current() -> BlockState | None:
    """The open payment() block's state, or None outside one."""
    return _state.get()


def decided() -> Decided | None:
    """Return what was decided about the payment running in the current payment block.

    For code the rail's SDK calls while it pays, such as a wallet that signs through a vault and passes the vault
    the decision tokens with the payload.

    Returns:
        The decision so far, or None outside a block or before anything has decided the payment.
    """
    state = _state.get()
    if state is None or not state.decisions:
        return None
    found = state.decided or {}
    return Decided(verdict=combine(state.decisions), intent=found.get("intent"), offer=found.get("offer"))


def claim(state: BlockState | None, owner: BlockOwner) -> TypeGuard[BlockState]:
    """Make owner the block's rail, unless another rail already paid in it."""
    if state is None:
        return False
    if state.owner not in (None, owner):
        return False
    state.owner = owner
    return True
