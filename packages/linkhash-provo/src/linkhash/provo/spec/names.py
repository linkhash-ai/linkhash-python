"""The fixed sets of names Provo's API and receipts use, as `StrEnum`s.

Each member is its own string (`Rail.X402 == "x402"`), so a plain string works wherever a member does. Values that a
rail's SDK or protocol defines (tokens, currencies, statuses, reason codes) stay plain strings, since a newer SDK
may add one."""

from __future__ import annotations

from enum import StrEnum

__all__ = [
    "CardIssuer",
    "PolicyMode",
    "Rail",
    "Transport",
    "VerdictKind",
]


class Rail(StrEnum):
    """A payment rail Provo has an adapter for, as an offer's `rail` names it."""

    X402 = "x402"
    MPP = "mpp"
    UCP = "ucp"
    ACP = "acp"
    CARD = "card"


class Transport(StrEnum):
    """How Provo checks out with a UCP business: over its REST binding, or over MCP."""

    REST = "rest"
    MCP = "mcp"


class CardIssuer(StrEnum):
    """A card issuer Provo has an adapter for, as the config names it."""

    STRIPE = "stripe"
    LITHIC = "lithic"


class VerdictKind(StrEnum):
    """The answer of a verdict, and of each decision in it."""

    ALLOW = "allow"
    DENY = "deny"
    ASK = "ask"


class PolicyMode(StrEnum):
    """How a decision counts.

    `local` was decided in this process, `enforce` by a policy service, and `shadow` is recorded but never enforced.
    """

    LOCAL = "local"
    SHADOW = "shadow"
    ENFORCE = "enforce"
