"""Where the clients' async calls wait on the policy engine and the vault: a pool of threads of their own.

The clients speak HTTP synchronously, so an async call runs the request on a thread. asyncio's default pool has
min(32, processors + 4) threads, shared with everything else the program runs on threads: payments made at once beyond
that wait their turn, though each thread only waits on the network. This pool is sized for waiting, and taken from
nobody else. Its threads are made only as they are needed.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

SERVICE_THREADS = 256  # the most requests to the services waited on at once, across the process

_pool: ThreadPoolExecutor | None = None
_making = threading.Lock()


def _threads() -> ThreadPoolExecutor:
    global _pool
    with _making:
        if _pool is None:
            _pool = ThreadPoolExecutor(max_workers=SERVICE_THREADS, thread_name_prefix="linkhash-services")
        return _pool


async def on_thread[T](call: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
    """Return what `call(*args, **kwargs)` returns, run on the services' pool, with the caller's context variables
    (as `asyncio.to_thread` runs it).

    Args:
        call: What to run.
        *args: Its arguments.
        **kwargs: Its keyword arguments.
    """
    context = contextvars.copy_context()
    run = functools.partial(context.run, call, *args, **kwargs)
    return await asyncio.get_running_loop().run_in_executor(_threads(), run)
