"""What attach() and setup() record on a client, and the kinds of client `rails=` takes.

A client carries its rail, whether it is sync, its agent name, and a checkout rail's own check before a credential."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

from ...spec.names import Rail

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    import httpx
    import requests
    from mpp.methods.tempo.session.client import SessionManager

    from ...rails.card import Cards
    from ..setting_up._rails import Rails


class McpSession(Protocol):
    """An MCP client session that a UCP checkout over MCP is paid through.

    Anything with an async `call_tool(name, arguments, ...)`, such as the MCP SDK's ClientSession or Client."""

    async def call_tool(self, name: str, arguments: dict[str, Any], /) -> Any: ...


# A client a rail's attach() returned: x402's (requests, httpx), MPP's (httpx, a session's manager), a checkout
# rail's (httpx, an MCP session), a card issuer's Cards
type AttachedClient = requests.Session | httpx.Client | httpx.AsyncClient | SessionManager | McpSession | Cards


# rails=, as pay(), quote() and discover() take it: what setup() returned, or the clients you attached, in order
type RailsGiven = Rails | Sequence[AttachedClient]


RAILS = (Rail.X402, Rail.MPP)  # what pay / quote pick between: the rails a 402 names


ALL_RAILS = tuple(Rail)  # what discover() knows


_MARK = "_provo_client"  # set by attach(): (rail, sync, transport)


_AGENT = "_provo_agent"  # set by provo.setup() on each client it makes: its config's agent name


def mark[C](client: C, rail: str, *, sync: bool, transport: str | None = None) -> C:
    """Record on a client attach() built which rail it pays over, whether it's sync, and (UCP) its transport."""
    setattr(client, _MARK, (Rail(rail), sync, transport))  # transport: UCP's rest or mcp, or an MPP session's
    return client


_BEFORE = "_provo_before_credential"  # set by a checkout rail's attach(): its own checks before a credential


def before_credential[C](client: C, check: Callable[[dict], None]) -> C:
    """Record a checkout rail's own check, such as its cap, to run before a credential is asked for.

    `check(checkout)` raises the block's refusal when it says no."""
    setattr(client, _BEFORE, check)
    return client


def check_before_credential(client: object, checkout: dict) -> None:
    """Run the checkout rail's own check (before_credential's) on checkout, if its client has one."""
    check = getattr(client, _BEFORE, None)
    if check is not None:
        check(checkout)


def stamp[C](client: C, agent_name: str) -> C:
    """Record on a client provo.setup() made its config's agent name: pay(rails=[it]) names the agent with it."""
    setattr(client, _AGENT, agent_name)
    return client


def attach_once(client: object, rail: str) -> None:
    """Refuse a client already attached for this rail.

    Two attachments would each refuse the other's payments, so nothing would be paid."""
    if (getattr(client, _MARK, None) or (None,))[0] == rail:
        raise ValueError(f"this client is already attached for {rail}: attach each client once")
