"""Run an async call to completion from sync code, which is how `pay()` runs `apay()`.

When this thread already runs an event loop, the call runs on a new thread with the caller's context (mandates,
payment block). A sync call on a running loop blocks it, so it warns instead of raising: notebooks run cells on an
event loop, and a sync `pay()` is what a reader tries first there.
"""

from __future__ import annotations

import asyncio
import contextvars
import warnings
from collections.abc import Coroutine
from concurrent.futures import ThreadPoolExecutor
from typing import Any


def warn_if_on_event_loop(called: str, awaited: str) -> None:
    """Warn (RuntimeWarning) when called on a running event loop, naming the async call to await instead."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    warnings.warn(
        f"{called}() was called on a running event loop, which it holds until the payment is done: use "
        f"`await {awaited}()` there",
        RuntimeWarning,
        stacklevel=3,
    )


def run_to_completion[T](coroutine: Coroutine[Any, Any, T]) -> T:
    """Run a coroutine from sync code and return its result."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coroutine)
    context = contextvars.copy_context()
    with ThreadPoolExecutor(1, thread_name_prefix="provo-pay") as pool:
        return pool.submit(context.run, asyncio.run, coroutine).result()
