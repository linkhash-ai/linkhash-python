"""Payment channels that payments name by id: x402's batch settlement and MPP's sessions.

`pay(channel="new")` opens a channel; `pay(channel=p.channel)` pays through it again by voucher alone, never topping
it up. Each channel's record is kept in a `ChannelStore`: this process's memory by default, or a store that several
processes share, given to `setup(channels=...)`. docs/channels.md explains how to use them.
"""

from __future__ import annotations

import json
import threading
import urllib.parse
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Protocol

from linkhash.core.errors import LinkHashError

if TYPE_CHECKING:
    from .block._payment import Payment

NEW = "new"  # pay(..., channel="new"): open a channel with this payment
OPEN, CLOSED = "open", "closed"


class ChannelStore(Protocol):
    """Where a `Rails` keeps its channels' records, keyed by channel id (lowercase).

    Give one that several processes share to `setup(channels=...)`, so a channel opened in one process can be paid
    through and closed in another.
    """

    def get(self, channel_id: str) -> str | None:
        """Return the record put last for a channel, or None.

        Args:
            channel_id: The channel's id, lowercase.
        """
        ...

    def put(self, channel_id: str, record: str) -> None:
        """Keep a channel's record, replacing any before it.

        Args:
            channel_id: The channel's id, lowercase.
            record: The record, as text.
        """
        ...

    def holding(self, channel_id: str) -> AbstractContextManager:
        """Return a lock on a channel, held while one payment goes through it or while it closes.

        The lock must hold across every process that shares the store, so a channel's running total moves one
        voucher at a time.

        Args:
            channel_id: The channel's id, lowercase.
        """
        ...


class MemoryChannels:
    """The default `ChannelStore`, in this process's memory. Its channels can be paid through in this process only."""

    def __init__(self) -> None:
        self._records: dict[str, str] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def get(self, channel_id: str) -> str | None:
        """Return the record put last for a channel, or None.

        Args:
            channel_id: The channel's id, lowercase.
        """
        return self._records.get(channel_id)

    def put(self, channel_id: str, record: str) -> None:
        """Keep a channel's record, replacing any before it.

        Args:
            channel_id: The channel's id, lowercase.
            record: The record, as text.
        """
        self._records[channel_id] = record

    def holding(self, channel_id: str) -> AbstractContextManager:
        """Return this process's lock on a channel.

        Args:
            channel_id: The channel's id, lowercase.
        """
        with self._guard:
            return self._locks.setdefault(channel_id, threading.Lock())


@dataclass(kw_only=True)
class Channel:
    """One channel's record, as a `ChannelStore` keeps it.

    Attributes:
        id: The channel's id as its rail names it (`0x...`, lowercase).
        rail: `"x402"` or `"mpp"`.
        network: x402's CAIP-2 network id, or `"tempo:<chain id>"`.
        seller: The origin it pays (`scheme://host[:port]`).
        url: Where it was opened, which closing it asks.
        state: `"open"` or `"closed"`.
        detail: The rail's own data. For x402, the channel's salt and the SDK's context, balance and running total;
            for MPP, pympp's channel entry.
        deposit: The receipt of its deposit, which tells a vault in any process which approval its vouchers are
            signed under.
    """

    id: str
    rail: str
    network: str
    seller: str
    url: str
    state: str = OPEN
    detail: dict = field(default_factory=dict)
    deposit: dict | None = None

    def to_json(self) -> str:
        """Return the record as compact JSON text."""
        return json.dumps(asdict(self), separators=(",", ":"), sort_keys=True)

    @classmethod
    def from_json(cls, text: str) -> Channel:
        """Read a record from the JSON text `to_json()` made.

        Args:
            text: The JSON text.
        """
        return cls(**json.loads(text))


class ChannelRefused(LinkHashError, ValueError):
    """Raised when a payment through a named channel isn't made. Nothing was signed.

    The channel is unknown here, closed, another seller's, or holds too little. A channel is never topped up; pay
    with `channel="new"` to open another.

    Attributes:
        channel: The channel's id.
        payment: The payment, with its receipt, when the seller had been asked; else None.
    """

    def __init__(self, message: str, *, channel: str | None = None, payment: Payment | None = None) -> None:
        super().__init__(message)
        self.channel, self.payment = channel, payment


def origin(url: str) -> str:
    """Return a URL's origin as a channel's seller is named: `scheme://host[:port]`, lowercase, no default port."""
    parts = urllib.parse.urlsplit(url)
    scheme, host = parts.scheme.lower(), (parts.hostname or "").lower()
    port = parts.port
    if port is None or (scheme, port) in (("http", 80), ("https", 443)):
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def load(store: ChannelStore, channel_id: str) -> Channel:
    """Return a channel's record; ChannelRefused when the store has none."""
    found = store.get(channel_id.lower())
    if found is None:
        raise ChannelRefused(f'no channel {channel_id} here: pay with channel="new" to open one', channel=channel_id)
    return Channel.from_json(found)


def payable(channel: Channel, url: str) -> None:
    """Raise ChannelRefused for a channel that is closed or another seller's, before the seller is asked."""
    if channel.state == CLOSED:
        raise ChannelRefused(
            f'channel {channel.id} is closed: pay with channel="new" to open another', channel=channel.id
        )
    if origin(url) != channel.seller:
        raise ChannelRefused(f"channel {channel.id} pays {channel.seller}, not {origin(url)}", channel=channel.id)


def too_little(channel_id: str, left: int, asked: int) -> str:
    """Return the refusal message for a channel whose deposit holds too little (amounts in atomic units)."""
    return (
        f"channel {channel_id} holds too little for this payment ({left} left of its deposit, {asked} asked): "
        'it isn\'t topped up; pay with channel="new" to open another'
    )
