"""`SellerConnections`: a hook to keep connections to sellers open between calls.

Each `apay()` call makes its own async clients for x402 and MPP and closes them afterward, so by default every call
opens new connections. Given `setup(connections=...)`, those clients send through transports you lend, which may
keep connections open and share them between rails. The library keeps no pool of its own.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:  # httpx comes with the rails' extra
    import httpx


class SellerConnections(Protocol):
    """Connections to sellers that calls share, given to `setup(connections=...)`."""

    def lent(self) -> httpx.AsyncBaseTransport:
        """Return a transport for one call's client.

        Called on the event loop the call pays on, once for each client the call makes. The transport is closed
        when that client is, so one lent from a shared pool must leave the pool open when closed. Its connections
        are used from that one loop only.

        Returns:
            An httpx async transport.
        """
        ...
