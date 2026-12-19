"""Shared fixtures. Every test but the live ones is offline: a connection to anything but this machine is refused,
and fails the test. When PROVO_EXPECT_INSTALLED is set (by scripts/live_from_local_index.py), the run stops unless
`provo` is that installed package, not the source tree."""

import ipaddress
import os
import socket
from importlib import metadata
from pathlib import Path

import pytest
from support.clock import slept  # noqa: F401  (the fixture: time.sleep recorded, not slept)

from linkhash import provo as _provo

LIVE = Path(__file__).resolve().parent / "integration" / "live"


@pytest.fixture
def seller():
    """A local x402 seller (tests/support/x402_seller.py). Skips when the x402 SDK isn't installed.
    The live tests define their own, which pays for real."""
    pytest.importorskip("x402", reason="install with: uv run --group x402 ...")
    from support.x402_seller import StubSeller

    s = StubSeller()
    yield s
    s.close()


def _on_this_machine(address: object) -> bool:
    """Whether a socket address is this machine's: a loopback address, "localhost", or a Unix socket's path."""
    if not isinstance(address, tuple):
        return True
    host = str(address[0]).split("%")[0]  # an IPv6 address may carry its interface
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False  # a host name other than localhost: reaching it would ask DNS first


def _named_here(host: object) -> bool:
    """Whether a name lookup stays on this machine: no host (a server's own address), "localhost", or a loopback
    address written out."""
    if host is None:
        return True
    name = (host.decode() if isinstance(host, bytes) else str(host)).split("%")[0]
    return name in ("", "localhost") or _on_this_machine((name, 0))


@pytest.fixture(autouse=True)
def offline(request, monkeypatch):
    """Nothing leaves this machine: a connection anywhere but a loopback address is refused, as an unreachable host
    would refuse it, and so is a lookup of any name but localhost, as an unknown name would fail. Either fails the
    test once it ends (so code that handles the refusal can't hide it). The live tests
    (tests/integration/live/) are the exception: they reach testnets and test modes, on purpose. It yields the
    addresses it refused, for a test of the guard itself (which empties it once it has checked)."""
    if LIVE in Path(request.path).parents:
        yield []
        return
    refused: list[object] = []
    connect, connect_ex, getaddrinfo = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo

    def checked(address: object) -> None:
        if not _on_this_machine(address):
            refused.append(address)
            raise ConnectionRefusedError(f"the tests are offline: no connection to {address!r}")

    def guarded_getaddrinfo(host, *args, **kwargs):
        if not _named_here(host):  # asking DNS already leaves the machine, before any connection
            refused.append(host)
            raise socket.gaierror(socket.EAI_NONAME, f"the tests are offline: no lookup of {host!r}")
        return getaddrinfo(host, *args, **kwargs)

    def guarded_connect(sock, address):
        checked(address)
        connect(sock, address)

    def guarded_connect_ex(sock, address):
        checked(address)
        return connect_ex(sock, address)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)
    yield refused
    assert refused == [], f"an offline test tried to reach another machine: {refused}"


def pytest_sessionstart(session):
    want = os.environ.get("PROVO_EXPECT_INSTALLED")
    if not want:
        return
    name, version = want.split("==")
    src = Path(__file__).resolve().parents[1] / "src"
    where = Path(_provo.__file__).resolve()
    if src in where.parents:
        pytest.exit(f"provo was imported from the source tree ({where}), not the installed package", 3)
    got = metadata.version(name)
    if got != version:
        pytest.exit(f"installed {name} is {got}, expected {version}", 3)
    print(f"\nprovo: {name}=={got}, installed from the local index, at {where.parent}")
