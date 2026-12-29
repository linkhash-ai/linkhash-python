"""The tests' offline guard (conftest.py's offline fixture, on for every test but the live ones): a connection to
another machine, or a lookup of its name, is refused before anything is sent, as an unreachable host or an unknown
name refuses it, and recorded so the test fails; a connection or lookup on this machine goes through."""

import os
import socket
import subprocess
import sys

import pytest
from support.paths import TESTS

ELSEWHERE = [("192.0.2.1", 9), ("2001:db8::1", 9, 0, 0), ("example.com", 80)]  # documentation addresses, and a name


@pytest.mark.parametrize("address", ELSEWHERE, ids=["ipv4", "ipv6", "a host name"])
def test_a_connection_to_another_machine_is_refused_and_recorded(offline, address):
    family = socket.AF_INET6 if len(address) == 4 else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as s:
        with pytest.raises(ConnectionRefusedError, match="the tests are offline"):
            s.connect(address)
        with pytest.raises(ConnectionRefusedError, match="the tests are offline"):
            s.connect_ex(address)
    assert offline == [address, address]
    offline.clear()  # checked here: the guard's own failure at the end of the test isn't wanted


def test_a_connection_on_this_machine_goes_through(offline):
    with socket.create_server(("127.0.0.1", 0)) as server, socket.socket() as s:
        s.connect(server.getsockname())
        accepted, _ = server.accept()
        accepted.close()
    assert offline == []


def test_a_lookup_of_another_machine_s_name_is_refused_and_recorded(offline):
    with pytest.raises(socket.gaierror, match="the tests are offline"):
        socket.getaddrinfo("example.com", 443)
    with pytest.raises(socket.gaierror, match="the tests are offline"):
        socket.create_connection(("example.com", 443), timeout=1)  # how most clients connect: a lookup first
    assert offline == ["example.com", "example.com"]
    offline.clear()  # checked here: the guard's own failure at the end of the test isn't wanted


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "::1", None])
def test_a_lookup_on_this_machine_goes_through(offline, host):
    assert socket.getaddrinfo(host, 80, type=socket.SOCK_STREAM)
    assert offline == []


SWALLOWS = """
import contextlib
import socket


def test_connects():
    with contextlib.suppress(OSError), socket.socket() as s:
        s.connect(("192.0.2.1", 9))


def test_looks_up():
    with contextlib.suppress(OSError):
        socket.getaddrinfo("example.com", 443)


def test_stays_here():
    with socket.create_server(("127.0.0.1", 0)) as server, socket.socket() as s:
        s.connect(server.getsockname())
"""


def test_a_test_that_reached_out_fails_even_when_its_code_hid_the_refusal(tmp_path):
    """Three tests run on their own under this conftest.py: each passes, and the two that tried another machine then
    fail at their end. Catches a guard that refuses and tells nobody."""
    (tmp_path / "conftest.py").write_text((TESTS / "conftest.py").read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / "test_reaching_out.py").write_text(SWALLOWS)
    ran = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", "-rE", "test_reaching_out.py"],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(TESTS), "PYTEST_ADDOPTS": ""},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert ran.returncode == 1 and "3 passed, 2 errors" in ran.stdout, ran.stdout[-3000:] + ran.stderr[-1000:]
    for name, address in (("test_connects", "('192.0.2.1', 9)"), ("test_looks_up", "'example.com'")):
        assert f"ERROR test_reaching_out.py::{name}" in ran.stdout
        assert f"an offline test tried to reach another machine: [{address}]" in ran.stdout
