"""What Provo reads from web3.py, through which it reads EVM chains: the names it imports, its client's settings, the
calls it makes, and the errors that say a node has no answer yet.

web3 comes with the x402 SDK's evm extra and pympp's tempo extra, neither of which pins a version. With pympp it
resolves to web3 7 (7.16.0, the version tested and compared with here); x402 alone installs web3 8, which is tested
too.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from . import _imports, _read

if TYPE_CHECKING:
    from ._report import Checks

DIST = PACKAGE = "web3"
# The client's settings Provo passes, by name
SETTINGS = {"web3.Web3": ("provider", "middleware"), "web3.Web3.HTTPProvider": ("endpoint_uri", "request_kwargs")}
HELPERS = ("to_checksum_address", "to_hex", "keccak")  # Web3's static helpers Provo calls
READS = ("block_number", "get_block", "get_logs", "get_transaction", "get_transaction_receipt", "call", "contract")
NOT_YET = ("BlockNotFound", "TransactionNotFound")  # a block or transaction the node hasn't seen: ask again later


def check(c: Checks) -> None:
    _imports.check(c, PACKAGE)
    for path, params in SETTINGS.items():
        found = _read.find(path)
        c.need(
            found is not None and _read.takes(found, *params),
            f"{path.removeprefix('web3.')}({', '.join(params)})",
            "web3's client",
            "Provo can't make its reader of a node",
        )
    web3 = _read.find("web3.Web3")
    for name in HELPERS:
        c.need(hasattr(web3, name), f"Web3.{name}", "web3's helpers", "Provo can't name an address, a hash or a topic")
    eth = _read.find("web3.eth.Eth")
    for name in READS:
        c.need(hasattr(eth, name), f"Eth.{name}", "web3's eth module", "Provo can't read that from a chain")
    for name in (*NOT_YET, "Web3RPCError"):
        c.need(
            _read.find(f"web3.exceptions.{name}") is not None,
            f"web3.exceptions.{name}",
            "web3's errors",
            "Provo can't tell a node with no answer yet, or an error reply, from an outage",
        )
