"""What each rail can do in this library: a fixed table, so a caller can tell "this rail can't" from "not done yet".

This is the vocabulary's `capabilities()` (specs/provo-vocabulary.md, Part C).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import overload


@dataclass(frozen=True, kw_only=True)
class RailCapabilities:
    """What one rail can do in this library, as `capabilities()` returns it.

    Attributes:
        rail: The rail's name.
        quote: Whether it can ask the price without paying. Cards can't; their quote says so.
        resolve: Whether it can settle an open receipt by asking the rail again, never paying again.
        money_back: How `check_refunds()` reads money that came back: `"issuer"` (the card's issuer), `"order"`
            (UCP's Get Order), `"webhook"` (the ACP order you received), or None when the rail exposes none.
        on_chain: Whether `check_on_chain()` can confirm its payments on their blockchain.
        clients: The clients `attach()` takes: `"sync"`, `"async"`, or both.
        discovered_by: How `discover()` knows a counterparty takes it: `"402"`, `"profile"` (UCP) or `"caller"`.
        mandate_to_merchant: Whether the user's AP2 mandate is checked after the policy and sent to the merchant
            (UCP's AP2 extension). On other rails a mandate doesn't apply.
        notes: A short note on limits.
    """

    rail: str
    quote: bool
    resolve: bool
    money_back: str | None
    on_chain: bool
    clients: tuple[str, ...]
    discovered_by: str
    mandate_to_merchant: bool
    notes: str = ""


_TABLE = (
    RailCapabilities(
        rail="x402",
        quote=True,
        resolve=True,
        money_back=None,
        on_chain=True,
        clients=("sync", "async"),
        discovered_by="402",
        mandate_to_merchant=False,
        notes="EVM (exact, upto), Solana and TON resolve from the chain",
    ),
    RailCapabilities(
        rail="mpp",
        quote=True,
        resolve=True,
        money_back=None,
        on_chain=True,
        clients=("async",),
        discovered_by="402",
        mandate_to_merchant=False,
        notes="pympp is async only; Tempo resolves from the chain",
    ),
    RailCapabilities(
        rail="acp",
        quote=True,
        resolve=True,
        money_back="webhook",
        on_chain=False,
        clients=("sync", "async"),
        discovered_by="caller",
        mandate_to_merchant=False,
        notes="ACP carries no mandate: your policy decides",
    ),
    RailCapabilities(
        rail="ucp",
        quote=True,
        resolve=True,
        money_back="order",
        on_chain=True,
        clients=("sync", "async"),
        discovered_by="profile",
        mandate_to_merchant=True,
        notes="on chain only when paid through an x402 payment handler; MCP sessions are async",
    ),
    RailCapabilities(
        rail="card",
        quote=False,
        resolve=True,
        money_back="issuer",
        on_chain=False,
        clients=("sync",),
        discovered_by="caller",
        mandate_to_merchant=False,
        notes="issuers: Stripe Issuing, Lithic",
    ),
)
CAPABILITIES = {c.rail: c for c in _TABLE}


@overload
def capabilities(rail: None = None) -> dict[str, RailCapabilities]: ...
@overload
def capabilities(rail: str) -> RailCapabilities: ...
def capabilities(rail: str | None = None) -> RailCapabilities | dict[str, RailCapabilities]:
    """Return what one rail can do, or every rail's capabilities.

    Args:
        rail: The rail's name, or None for all of them.

    Returns:
        One `RailCapabilities`, or a dict of them by rail.

    Raises:
        ValueError: The rail is unknown.
    """
    if rail is None:
        return dict(CAPABILITIES)
    if rail not in CAPABILITIES:
        raise ValueError(f"unknown rail {rail!r}: one of {', '.join(CAPABILITIES)}")
    return CAPABILITIES[rail]
