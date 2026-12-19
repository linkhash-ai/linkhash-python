"""`RailListing`: one row of `Rails.list_rails()`."""

from __future__ import annotations

from typing import Literal, NotRequired, TypedDict


class RailListing(TypedDict):
    """One rail Provo knows, and whether a config sets it up, as `Rails.list_rails()` lists it.

    Attributes:
        rail: The rail's name, such as "x402".
        status: "configured" when the config sets it up, else "unconfigured".
        networks: The CAIP-2 ids it pays on: none for your own `mpp_methods`, the checkouts or cards.
        channels: x402 and MPP only: the networks that pay through a payment channel.
        transports: UCP only: the transports it checks out over, such as "rest" and "mcp".
        issuers: The card rail only: the card issuers set up, such as "stripe".
    """

    rail: str
    status: Literal["configured", "unconfigured"]
    networks: list[str]
    channels: NotRequired[list[str]]
    transports: NotRequired[list[str]]
    issuers: NotRequired[list[str]]
