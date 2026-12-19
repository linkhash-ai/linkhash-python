"""The engine's and the vault's clients reach their service over one pool of connections for each service, shared by
every sender of its address (http_sender), so a payment's requests don't each open one. A connection the service closed
is never used again; a request is sent once more only when a kept
connection was closed with nothing of an answer back, and never after part of an answer arrived, after a timeout, or on
a new connection. Each request waits as long as its own sender says. Through a proxy, each request goes as it did
before, on a connection of its own. Each against a stand-in service that counts the connections it is reached
through."""

import threading

import pytest
from support.http_service import AND_CLOSE, HANG_UP, HANG_UP_PARTWAY, LATE, NOT_JSON, HttpService

from linkhash.core.errors import EngineUnavailable
from linkhash.core.services.protocol import http_sender

PATH = "/v1/answer"


@pytest.fixture
def service():
    running = HttpService()
    yield running
    running.stop()


def plain_sender(url: str, timeout: float):
    return http_sender(url, timeout)


def ask(send, path: str = PATH) -> dict:
    status, answer = send("POST", path, b"{}", {})
    assert status == 200
    return answer


def test_requests_one_after_another_go_over_one_connection(service):
    send = plain_sender(service.url, 5)
    assert [ask(send)["n"] for _ in range(20)] == list(range(1, 21))
    assert service.connections == 1


def test_requests_at_the_same_time_take_a_connection_each_and_keep_them(service):
    send, ready, answered = plain_sender(service.url, 5), threading.Barrier(8), []

    def pay():
        ready.wait()
        answered.extend(ask(send)["n"] for _ in range(5))

    threads = [threading.Thread(target=pay) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(answered) == list(range(1, 41)) and service.connections <= 8
    opened = service.connections
    for _ in range(10):
        ask(send)
    assert service.connections == opened  # the ones kept open are used again


def test_a_connection_the_service_closed_while_idle_isnt_used_again():
    service = HttpService(keep_alive_seconds=0.2)
    try:
        send = plain_sender(service.url, 5)
        ask(send)
        assert service.wait_until_closed(1) == 1  # the service's keep-alive time ran out
        assert ask(send)["n"] == 2
        assert (service.received, service.connections) == ([PATH, PATH], 2)  # each request sent once
    finally:
        service.stop()


def test_a_kept_connection_closed_with_nothing_of_an_answer_back_is_sent_on_once_more(service):
    send = plain_sender(service.url, 5)
    ask(send)
    service.then(HANG_UP)  # it takes the next request, and closes the connection without a word
    assert ask(send, "/v1/second")["n"] == 3
    assert service.received == [PATH, "/v1/second", "/v1/second"] and service.connections == 2


def test_a_new_connection_closed_with_nothing_of_an_answer_back_isnt_sent_on_again(service):
    service.then(HANG_UP)
    with pytest.raises(EngineUnavailable, match="POST /v1/answer: RemoteDisconnected"):
        ask(plain_sender(service.url, 5))
    assert service.received == [PATH]


def test_a_request_whose_answer_was_cut_off_partway_isnt_sent_again(service):
    send = plain_sender(service.url, 5)
    ask(send)
    service.then(HANG_UP_PARTWAY)
    with pytest.raises(EngineUnavailable, match="POST /v1/second: IncompleteRead"):
        ask(send, "/v1/second")
    assert service.received == [PATH, "/v1/second"]


def test_a_request_answered_too_late_isnt_sent_again():
    service = HttpService(late_seconds=0.6)
    try:
        send = plain_sender(service.url, 0.3)
        ask(send)
        service.then(LATE)
        with pytest.raises(EngineUnavailable, match="POST /v1/second: TimeoutError"):
            ask(send, "/v1/second")
        assert service.received == [PATH, "/v1/second"]
    finally:
        service.stop()


def test_a_service_that_closes_each_connection_after_answering_is_reached_on_a_new_one(service):
    service.always = AND_CLOSE
    send = plain_sender(service.url, 5)
    assert [ask(send)["n"] for _ in range(3)] == [1, 2, 3]
    assert service.connections == 3


def test_a_service_under_a_path_gets_each_request_under_it(service):
    ask(plain_sender(service.url + "/engine/", 5))
    assert service.received == ["/engine" + PATH]


def test_an_answer_that_isnt_json_is_unavailable_unless_it_is_an_error():
    for status, said in [(200, None), (503, (503, None))]:
        service = HttpService(status=status)
        try:
            service.always = NOT_JSON
            send = plain_sender(service.url, 5)
            if said is None:
                with pytest.raises(EngineUnavailable, match="POST /v1/answer: JSONDecodeError"):
                    send("POST", PATH, b"{}", {})
            else:
                assert send("POST", PATH, b"{}", {}) == said
        finally:
            service.stop()


def test_close_closes_the_connections_kept_open_and_the_next_request_opens_one(service):
    send = plain_sender(service.url, 5)
    ask(send)
    send.close()
    assert service.wait_until_closed(1) == 1
    ask(send)
    assert service.connections == 2


def test_through_a_proxy_each_request_goes_as_before_on_a_connection_of_its_own(service, monkeypatch):
    for name in ("NO_PROXY", "no_proxy", "http_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTP_PROXY", service.url)  # the stand-in is the proxy: it answers what it is sent
    send = plain_sender("http://engine.example:8080", 5)
    ask(send)
    ask(send)
    assert service.received == ["http://engine.example:8080" + PATH] * 2 and service.connections == 2


def test_senders_of_one_address_share_its_connections(service):
    one, another = plain_sender(service.url, 5), plain_sender(service.url, 30)
    assert [ask(one)["n"], ask(another)["n"], ask(one)["n"]] == [1, 2, 3]
    assert service.connections == 1


def test_each_request_waits_as_long_as_its_own_sender_says_on_shared_connections():
    service = HttpService(late_seconds=0.6)
    try:
        hasty, patient = plain_sender(service.url, 0.3), plain_sender(service.url, 5)
        ask(patient)
        service.then(LATE, LATE)
        with pytest.raises(EngineUnavailable, match="TimeoutError"):
            ask(hasty)
        assert ask(patient)["n"] == 3  # late too, and waited for
    finally:
        service.stop()
