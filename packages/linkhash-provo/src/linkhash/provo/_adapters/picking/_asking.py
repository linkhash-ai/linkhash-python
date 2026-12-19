"""Asking the merchant its price once, unpaid, with `ask()` and `aask()`: the 402 every URL rail's quote reads."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from typing import TYPE_CHECKING, Any

from .. import _reading
from .._http import unpaid_async_client, unpaid_session
from .._options import REQUESTS_TIMEOUT
from .._replay import answer_of
from ._via import _async_via, _sync_via

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    import httpx
    import requests

    from ...mandates.ap2 import Mandate
    from .._ceiling import Ceiling
    from .._policy import Policy
    from .._replay import Answer
    from ._marks import AttachedClient, RailsGiven


@contextmanager
def _deciding(
    policy: Sequence[Policy | Ceiling] | None,
    mandate: Mandate | list[Mandate] | tuple[Mandate, ...] | None,
    mandate_ref: str | None = None,
) -> Iterator[None]:
    """Open the call's mandates and the library's own per-call policies around one call.

    The per-call policies, such as pay(q)'s quoted price, decide before the policy the rails were set up or attached
    with. Callers never give a policy to a call. Raises TypeError, before anything is sent, when a mandate isn't one
    `mandate()` returned."""
    levels = list(policy or ())
    mandates = [] if mandate is None else mandate if isinstance(mandate, (list, tuple)) else [mandate]
    if mandates:
        from ...mandates.ap2 import Mandate  # its module imports AP2's SDK only when a mandate is made

        if not all(isinstance(m, Mandate) for m in mandates):
            raise TypeError(
                "mandate: what linkhash.provo.mandates.ap2.mandate() returned, or a list of them, one per currency"
            )
        if mandate_ref is not None:
            raise ValueError("mandate= names itself on the receipt: drop mandate_ref")
    from .._ceiling import Ceiling, opened_beside
    from .._policy import beside

    with ExitStack() as stack:
        for m in mandates:  # one per currency: a second for the same raises ValueError, before anything is sent
            stack.enter_context(m)
        for level in reversed(levels):  # the first given ends up innermost: it decides first
            stack.enter_context(opened_beside(level) if isinstance(level, Ceiling) else beside(level))
        yield


def _rail_quote(rail: str, sync: bool) -> Callable[..., Any]:
    """That rail's own quote (sync) or aquote (async)."""
    import importlib

    return getattr(importlib.import_module(f"linkhash.provo.rails.{rail}"), "quote" if sync else "aquote")


def _request(headers: dict | None, params: dict | None, json: Any, data: Any, timeout: float | None) -> dict:
    """The HTTP options given to pay, quote or discover, named as requests and httpx both name them.

    Auth, cookies and TLS belong to the client: set them on the client you attach, or with setup(auth=). The
    options are named parameters so a mistyped one raises TypeError before anything is sent."""
    given = {"headers": headers, "params": params, "json": json, "data": data, "timeout": timeout}
    return {k: v for k, v in given.items() if v is not None}


def _waiting(client: object, request_options: dict) -> dict:
    """Add the library's REQUESTS_TIMEOUT for a requests client given no timeout.

    requests has no default, so the call would wait on a stalled seller forever. A timeout the caller gave stays,
    and httpx clients keep their own."""
    import requests

    if "timeout" in request_options or not isinstance(client, requests.Session):
        return request_options
    return {**request_options, "timeout": REQUESTS_TIMEOUT}


def _probe(
    like: object, url: str, method: str, request_options: dict
) -> tuple[Answer | requests.Response | None, Exception | None]:
    """Ask the seller unpaid and return (answer, None) or (None, error).

    The request goes through a plain copy of `like`, your client, with its headers, auth, cookies and TLS, never
    through your client itself, which would pay. An answer reached after a redirect stays a response and isn't
    replayed."""
    import requests

    try:
        with unpaid_session(like) if isinstance(like, requests.Session) else requests.Session() as plain:
            response = _reading.request(plain, method, url, **_waiting(plain, request_options))
            return answer_of(response) or response, None
    except Exception as e:  # unreachable, timed out, refused
        return None, e


async def _aprobe(
    like: object, url: str, method: str, request_options: dict
) -> tuple[Answer | httpx.Response | None, Exception | None]:
    import httpx

    try:
        async with unpaid_async_client(like) if isinstance(like, httpx.AsyncClient) else httpx.AsyncClient() as plain:
            response = await _reading.arequest(plain, method, url, **request_options)
            return answer_of(response) or response, None
    except Exception as e:
        return None, e


def _first(via: dict) -> AttachedClient:
    """The client the probe copies: your first choice."""
    return next(iter(via.values()))


def ask(via: RailsGiven, url: str, method: str, request_options: dict) -> tuple:
    """Ask the merchant once, unpaid, for every URL rail of a call, and return (response, error).

    Goes through a plain copy of your first sync client for the URL rails. Each rail then reads the same answer."""
    return _probe(_first(_sync_via(via)), url, method, request_options)


async def aask(via: RailsGiven, url: str, method: str, request_options: dict) -> tuple:
    """ask(), through a copy of your first async client for the URL rails."""
    async with _async_via(via) as clients:
        return await _aprobe(_first(clients), url, method, request_options)
