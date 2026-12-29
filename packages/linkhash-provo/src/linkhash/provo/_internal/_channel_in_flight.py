"""The named channel a payment in flight goes through, which the rails' hooks ask before anything is signed.

x402's before-payment hook asks with the seller's terms, an MPP session's transport with its challenge. A refusal
stops the payment: its receipt says why, and `pay()` raises ChannelRefused.
"""

from __future__ import annotations

import contextvars
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from .block._block_state import BlockState


class Naming(Protocol):
    why: str | None  # why the channel refused the payment, once it has

    def refused(self, asked: Any, /) -> str | None:
        """Return None to pay what the seller asks through the channel, else why not.

        Args:
            asked: x402's PaymentRequirements or an MPP challenge.
        """
        ...


_naming: contextvars.ContextVar[Naming | None] = contextvars.ContextVar("provo_channel", default=None)


def current() -> Naming | None:
    return _naming.get()


@contextmanager
def through(naming: Naming) -> Iterator[None]:
    token = _naming.set(naming)
    try:
        yield
    finally:
        _naming.reset(token)


def refuse(state: BlockState, asked: Any) -> str | None:
    """Ask the channel in flight, if any, about what the seller asks; return why not, or None to go on.

    A refusal is recorded on the block's state, as why the payment was aborted, and on the channel.
    """
    naming = current()
    why = naming.refused(asked) if naming is not None else None
    if naming is not None and why is not None:
        state.aborted = naming.why = why
    return why
