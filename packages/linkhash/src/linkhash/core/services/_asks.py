"""What became of an ask, by its id: an agent that was answered "ask" learning that a person has answered, so that
it knows when to try its action again.

The answer is a notice, not a permission. Nothing here acts or approves: the action is decided when it is tried
again, where every cap is checked. So an agent that waits no longer than it can afford, sets the work aside and asks
again later (asked(), with no wait) loses nothing. A payment, its verdict or the ApprovalRequired that carries it
is resolved to the id first.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable

from linkhash.core.errors import EngineUnavailable, IntegrationError

from ._connection import EngineConnection

WAITING, APPROVED, REFUSED, LAPSED, USED = "waiting", "approved", "refused", "lapsed", "used"
HELD_SECONDS = 60  # the longest the engine holds one call for a person's answer
PAUSE_SECONDS = 2.0  # between two calls the engine didn't hold: too many were waiting, or it couldn't answer
_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def checked(about: object) -> str:
    """Return an ask's id, or that of the decision that asked, as the engine is asked by it."""
    if not isinstance(about, str) or not _ID.match(about):
        raise IntegrationError("that isn't an ask, nor an action the engine answered with one")
    return about


def asked(instance: EngineConnection, ask_id: str, wait: float = 0) -> dict:
    """Return what became of an ask: `{"askId", "state", "expiresAt"}`.

    The state is waiting, approved, refused, lapsed or used.

    Args:
        instance: The agent's instance that asked.
        ask_id: The ask's id, or that of the decision that asked.
        wait: How many seconds the engine may hold the call while the ask still waits (60 at most): it answers the
            moment a person does.

    Raises:
        IntegrationError: The engine doesn't know it as this agent's ask.
    """
    held = max(0.0, min(float(wait), HELD_SECONDS))
    path = f"/v1/agent/asks/{checked(ask_id)}" + (f"?wait={held:g}" if held > 0 else "")
    # held, the call is waited on for as long as the engine may hold it, and no longer
    status, answer = instance.request("GET", path, patient=held if held > 0 else False)
    if status != 200 or not isinstance(answer, dict) or "state" not in answer:
        detail = (answer or {}).get("error") if isinstance(answer, dict) else None
        raise IntegrationError(f"GET {path}: HTTP {status}" + (f" ({detail})" if detail else ""))
    return answer


def wait_for_answer(
    instance: EngineConnection,
    ask_id: str,
    timeout: float,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], object] = time.sleep,
) -> str:
    """Wait for a person's answer, for `timeout` seconds at most, and return the ask's state then.

    "waiting" means the time ran out with nobody having answered: ask again later. An engine that can't answer for a
    moment is asked again. An engine that holds a call past what it was asked to is waited on for the instance's own
    timeout more, never for longer.

    Args:
        instance: The agent's instance that asked.
        ask_id: The ask's id, or that of the decision that asked.
        timeout: The most seconds to wait.
        clock: The time in seconds, in place of the machine's monotonic clock.
        sleep: What waits between two calls the engine didn't hold.

    Raises:
        IntegrationError: The engine says the ask isn't this agent's.
    """
    ask_id, until = checked(ask_id), clock() + timeout
    while True:
        left, began = until - clock(), clock()
        try:
            state = asked(instance, ask_id, wait=max(left, 0))["state"]
        except EngineUnavailable:
            state = WAITING
        if state != WAITING or (left := until - clock()) <= 0:
            return state
        if clock() - began < 1:  # the engine didn't hold the call: don't ask it again at once
            sleep(min(PAUSE_SECONDS, left))
