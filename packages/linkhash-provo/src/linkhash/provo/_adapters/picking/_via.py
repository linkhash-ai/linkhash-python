"""Which of your clients reaches the merchant for a rail, sync or async, and the agent it pays for."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from ._marks import _AGENT, _MARK, ALL_RAILS, RAILS

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from ..setting_up._rails import Rails
    from ._marks import RailsGiven


def _check_via(via: RailsGiven, *, sync: bool) -> dict:
    """Return {rail: client} from the attached clients in via, each checked to be of the kind asked for."""
    if isinstance(via, dict) or not isinstance(via, (list, tuple)):
        raise TypeError("rails: what provo.setup() returned, or a list of the clients attach() returned, in order")
    picked, others = {}, []
    for client in via:
        rail, is_sync, _ = getattr(client, _MARK, (None, None, None))
        if rail in ALL_RAILS and rail not in RAILS:
            others.append(rail)  # a checkout's or a card's: another option pays with it
            continue
        if rail not in RAILS:
            raise TypeError(f"rails: {type(client).__name__} isn't an x402 or MPP client Provo attached (attach())")
        if rail in picked:
            raise ValueError(f"rails: two {rail} clients; give one per rail")
        if is_sync != sync:
            kind, use = ("sync", "provo.pay / provo.quote") if is_sync else ("async", "await provo.apay / provo.aquote")
            raise TypeError(f"rails: the {rail} client is {kind}: use {use}")
        picked[rail] = client
    if not picked and others:
        raise TypeError(
            f"rails: a URL pays over x402 or MPP (a 402 names them); to pay with your {others[0]} client, name it in "
            f"options=provo.{others[0]}(...) (provo.discover() says whether the counterparty takes it)"
        )
    if not picked:
        raise ValueError("rails: give at least one client")
    return picked


def _rails(via: RailsGiven) -> Rails | None:
    """via, if it's what provo.setup() returned (else None)."""
    from ..setting_up._rails import Rails

    return via if isinstance(via, Rails) else None


def _sync_via(via: RailsGiven) -> dict:
    """{rail: client}: the sync clients to pay through, in order."""
    rails = _rails(via)
    if rails is None:
        return _check_via(via, sync=True)
    from ..setting_up._rails import sync_clients

    picked = sync_clients(rails)
    if not picked:
        raise TypeError(_no_402_client(rails, sync=True))
    return picked


def _no_402_client(rails: Rails, *, sync: bool) -> str:
    """What to say when a setup()'s rails have no client for a URL's 402 (x402, MPP) of the kind asked for."""
    from ..setting_up._rails import has_rail

    if sync and has_rail(rails, "mpp"):
        return "rails: these have no sync client (MPP pays through async ones): await provo.apay"
    return (
        "rails: these set up no x402 or MPP to pay a URL's 402: for a checkout or a card, name it in options= "
        "(provo.ucp, provo.acp, provo.card)"
    )


@asynccontextmanager
async def _async_via(via: RailsGiven) -> AsyncIterator[dict]:
    """{rail: client}: the async clients to pay through, in order; a setup()'s are made for this call."""
    rails = _rails(via)
    if rails is None:
        yield _check_via(via, sync=False)
        return
    from ..setting_up._rails import async_clients

    async with async_clients(rails) as picked:
        if not picked:
            raise TypeError(_no_402_client(rails, sync=False))
        yield picked


def _agent(via: RailsGiven, agent_name: str | None) -> str:
    """Return the agent's name: the one given, else the config's for rails or clients that provo.setup() made."""
    if agent_name is not None:
        return agent_name
    rails = _rails(via)
    if rails is not None:
        return rails.agent_name
    names: set[Any] = {getattr(c, _AGENT, None) for c in via} if isinstance(via, (list, tuple)) and via else {None}
    if len(names) == 1 and None not in names:
        return names.pop()
    if len(names - {None}) > 1:
        raise TypeError("agent_name: these clients come from configs that name different agents: say which pays")
    raise TypeError(
        "agent_name: the agent's name, written to each receipt (rails from provo.setup() take its config's, and so do "
        "the clients it made)"
    )


def _hint(via: RailsGiven, sync: bool) -> str:
    """A hint for when the seller offers only a rail this call can't use: MPP, from a sync call."""
    from ..setting_up._rails import has_rail

    rails = _rails(via)
    return "MPP pays through async clients: await provo.apay" if sync and rails and has_rail(rails, "mpp") else ""


def _only(via: dict, rail: str | None) -> dict:
    """Keep via to the one rail asked for, if any. Raises ValueError before anything is sent."""
    if rail is None:
        return via
    if rail not in RAILS:
        raise ValueError(f"rail: pay and quote pay over {' or '.join(RAILS)}, not {rail!r}")
    if rail not in via:
        raise ValueError(f"rail={rail!r}, but via has no {rail} client")
    return {rail: via[rail]}
