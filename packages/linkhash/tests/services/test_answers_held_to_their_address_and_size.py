"""What a service answers is held to the address it was asked at, and to a size: a redirect is never followed (it
decided nothing: EngineUnavailable), so the instance's credentials never go to another address, through a proxy as
without one; an answer longer than the
most a sender reads is read no further, and nothing was decided (EngineUnavailable); an answer that arrives a byte
at a time is given the request's time, all of it, not that much for each byte; and an answer nested deeper than the
library reads is no answer. Each against a stand-in service."""

import time

import pytest
from support.http_service import DEEP, DRIP, LARGE, REDIRECT, HttpService

from linkhash.core.errors import EngineUnavailable
from linkhash.core.services.protocol import http_sender

CREDENTIALS = {"Authorization": "Bearer the-instance-s-jwt"}


@pytest.fixture
def service():
    running = HttpService(large_bytes=64 * 1024)
    yield running
    running.stop()


@pytest.mark.parametrize("proxied", [False, True])
def test_a_redirect_is_answered_as_itself_and_the_credentials_go_nowhere_else(service, monkeypatch, proxied):
    for name in ("NO_PROXY", "no_proxy", "http_proxy", "HTTP_PROXY"):
        monkeypatch.delenv(name, raising=False)
    url = service.url
    if proxied:
        monkeypatch.setenv("HTTP_PROXY", service.url)  # the stand-in is the proxy: it answers what it is sent
        url = "http://engine.example:8080"
    service.then(REDIRECT)
    with pytest.raises(EngineUnavailable, match="JSONDecodeError"):  # a redirect decided nothing
        http_sender(url, 5)("POST", "/v1/ask", b"{}", CREDENTIALS)
    assert len(service.received) == 1 and not any("elsewhere" in path for path in service.received)
    assert service.authorized == [CREDENTIALS["Authorization"]]


@pytest.mark.parametrize("proxied", [False, True])
def test_an_answer_longer_than_the_sender_reads_decided_nothing(service, monkeypatch, proxied):
    for name in ("NO_PROXY", "no_proxy", "http_proxy", "HTTP_PROXY"):
        monkeypatch.delenv(name, raising=False)
    url = service.url
    if proxied:
        monkeypatch.setenv("HTTP_PROXY", service.url)
        url = "http://engine.example:8080"
    send = http_sender(url, 5, max_bytes=1024)
    service.then(LARGE)
    with pytest.raises(EngineUnavailable, match="AnswerTooLarge"):
        send("POST", "/v1/ask", b"{}", {})
    assert send("POST", "/v1/ask", b"{}", {})[0] == 200  # the next answer, of a size to read, is read


def test_an_answer_within_the_size_is_read_whole(service):
    service.then(LARGE)
    status, answer = http_sender(service.url, 5)("POST", "/v1/ask", b"{}", {})  # 4 MiB by default
    assert status == 200 and len(answer["filler"]) == 64 * 1024


def proxy_or_not(service: HttpService, monkeypatch, proxied: bool) -> str:
    """The address to ask: the service itself, or another through it as the proxy (urllib's way)."""
    for name in ("NO_PROXY", "no_proxy", "http_proxy", "HTTP_PROXY"):
        monkeypatch.delenv(name, raising=False)
    if not proxied:
        return service.url
    monkeypatch.setenv("HTTP_PROXY", service.url)
    return "http://engine.example:8080"


@pytest.mark.parametrize("proxied", [False, True])
def test_an_answer_that_arrives_a_byte_at_a_time_is_given_the_request_s_time_and_no_more(monkeypatch, proxied):
    """Each byte comes within the timeout; all of them take many times it. Catches a timeout that is for each read
    from the socket, which a service could hold a payment on for as long as it liked."""
    service = HttpService(drip_seconds=0.15)
    try:
        url = proxy_or_not(service, monkeypatch, proxied)
        service.then(DRIP)
        began = time.monotonic()
        with pytest.raises(EngineUnavailable, match="TimeoutError"):
            http_sender(url, 0.6)("POST", "/v1/evaluate", b"{}", CREDENTIALS)
        assert time.monotonic() - began < 1.5
    finally:
        service.stop()


@pytest.mark.parametrize("proxied", [False, True])
def test_an_answer_nested_deeper_than_the_library_reads_is_no_answer(service, monkeypatch, proxied):
    """Catches a RecursionError (or a crash of the process's stack) escaping the transport as anything but
    EngineUnavailable."""
    url = proxy_or_not(service, monkeypatch, proxied)
    service.then(DEEP)
    with pytest.raises(EngineUnavailable, match="ValueError"):
        http_sender(url, 5)("GET", "/v1/jwks", None, {})
