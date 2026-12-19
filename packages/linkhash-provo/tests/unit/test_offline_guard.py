"""The tests' offline guard (conftest.py's offline fixture, on for every test but the live ones): a connection to
another machine, or a lookup of its name, is refused before anything is sent, as an unreachable host or an unknown
name refuses it, and recorded so the test fails; a connection or lookup on this machine goes through."""

import socket

import pytest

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
