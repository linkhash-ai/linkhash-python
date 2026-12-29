"""One `pay()` or `apay()` call, as the `payment()` blocks it opens see it.

The call carries the purpose and principal the receipts record, how the purpose is written (`setup(personal=...)`),
and the attempt counter. Each block is one attempt, numbered 1, 2, 3 in the order tried (`attempt.attemptNo`); a
second call under the same key starts at 1 again. The call lives in a ContextVar, so the blocks it opens, and the
tasks and threads they run in, see it.
"""

from __future__ import annotations

import contextvars
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from threading import Lock
from typing import Any


@dataclass
class Call:
    purpose: str | None = None  # the payment's purpose, which its receipts carry hashed
    principal: str | None = None  # who the agent acts for
    personal: Any = None  # how the purpose is written to receipts (a Personal); None for the library's default
    made: list = field(default_factory=list)  # each block's Payment that made a receipt, in the order they ended
    within: list = field(default_factory=list)  # the calls made inside it: a credential step that itself pays
    _tried: int = 0
    _lock: Lock = field(default_factory=Lock, repr=False)

    def next_attempt(self) -> int:
        with self._lock:
            self._tried += 1
            return self._tried

    def made_within(self, payment: object) -> bool:
        """Whether a call made inside this one, at any depth, made this payment."""
        return any(any(payment is p for p in c.made) or c.made_within(payment) for c in self.within)


_call: contextvars.ContextVar[Call | None] = contextvars.ContextVar("provo_call", default=None)


def current() -> Call | None:
    """Return the `pay()` or `apay()` call running here, or None inside a `payment()` block of your own."""
    return _call.get()


@contextmanager
def calling(*, purpose: str | None, principal: str | None, personal: Any) -> Iterator[Call]:
    """Run one `pay()` or `apay()` call; the blocks opened inside are its attempts.

    Yields the call. `call.made` holds each block's payment, which is how the receipts are reached when the call is
    stopped from outside (a canceled task, Ctrl-C).
    """
    call, outer = Call(purpose, principal, personal), _call.get()
    if outer is not None:
        outer.within.append(call)
    token = _call.set(call)
    try:
        yield call
    finally:
        _call.reset(token)
