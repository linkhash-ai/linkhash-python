"""An instance's life at an engine answering as the protocol says: its JWT renewed before it runs out and when the
engine turns it away as stale, its key replaced before its certificate lapses (a replacement whose answer was lost
finished at once), a request awaited, and the address it is given."""

import asyncio
import time

import pytest
from service_stand_ins.engine import EngineStandIn

from linkhash.core.errors import EngineUnavailable, IntegrationError
from linkhash.core.services import Instance
from linkhash.core.services.protocol import answered, http_sender

ROTATE = "/v1/instances/rotate"


class Losing:
    """The network between an instance and the engine: it carries every request, and loses the answers it is told to
    (the engine acts on the request all the same); after a lost answer, it carries none of the next `then_drop`."""

    def __init__(self, url: str):
        self._send, self.asked = http_sender(url, 5.0), []
        self.lose: set[str] = set()  # paths whose next answer is lost
        self.then_drop, self._dropping = 0, 0

    def __call__(self, method, path, body, headers):
        self.asked.append(path)
        if self._dropping:
            self._dropping -= 1
            raise EngineUnavailable(f"{method} {path}: TimeoutError")
        answer = self._send(method, path, body, headers)
        if path in self.lose:
            self.lose.discard(path)
            self._dropping = self.then_drop
            raise EngineUnavailable(f"{method} {path}: TimeoutError")
        return answer


CERTIFICATE_SECONDS, PAST_HALF = 60, 31  # past half of it, and within the clock difference the stand-in allows


class MovedClock:
    """An instance's clock: the machine's, moved on by what a test lets pass. A certificate gets old without a wait
    on a real one so short that a slow machine lets it lapse."""

    def __init__(self):
        self.ahead = 0

    def __call__(self) -> float:
        return time.time() + self.ahead


@pytest.fixture
def engine():
    served = EngineStandIn()
    yield served
    served.close()


def test_a_jwt_about_to_run_out_is_renewed_before_the_request(engine, tmp_path):
    now = [time.time()]
    instance = Instance(engine.url, key_file=tmp_path / "i.json", enrollment_token=engine.token(), clock=lambda: now[0])
    first = instance.identity["jwt"]
    now[0] += engine.jwt_seconds - 10  # ten seconds left of it
    assert instance.identity["jwt"] != first


def test_a_jwt_naming_a_policy_the_group_no_longer_has_is_renewed_once(engine, tmp_path):
    instance = Instance(engine.url, key_file=tmp_path / "i.json", enrollment_token=engine.token())
    instance.identity  # noqa: B018 (enrolls)
    engine.move_to("ops")  # the JWT names research's policy: stale
    status, me = instance.request("GET", "/v1/instances/me")
    assert status == 200 and me is not None and me["policyId"] == "acme/ops"
    assert asyncio.run(instance.arequest("GET", "/v1/instances/me"))[0] == 200


def test_a_key_whose_certificate_is_about_to_lapse_is_replaced(tmp_path):
    engine = EngineStandIn(certificate_seconds=CERTIFICATE_SECONDS)
    try:
        clock = MovedClock()
        instance = Instance(engine.url, key_file=tmp_path / "i.json", enrollment_token=engine.token(), clock=clock)
        first = instance.identity["instanceFp"]
        assert first == instance.fingerprint and engine.instances() == [first]
        clock.ahead = PAST_HALF
        assert instance.identity["instanceFp"] == instance.fingerprint != first
        assert engine.instances() == [instance.fingerprint]
        again = instance.rotate()
        assert again["instanceFp"] == instance.fingerprint and engine.instances() == [instance.fingerprint]
    finally:
        engine.close()


def test_a_certificate_shorter_than_two_days_is_replaced_at_half_its_length_not_before_every_request(tmp_path):
    """Catches a key replaced whenever fewer than 24 hours are left: before every request, for a short certificate."""
    engine = EngineStandIn(certificate_seconds=CERTIFICATE_SECONDS)
    network = Losing(engine.url)
    try:
        clock = MovedClock()
        instance = Instance(
            engine.url, key_file=tmp_path / "i.json", enrollment_token=engine.token(), send=network, clock=clock
        )
        for _ in range(5):
            assert instance.request("GET", "/v1/instances/me")[0] == 200
        assert network.asked.count(ROTATE) == 0 and len(engine.instances()) == 1
        clock.ahead = PAST_HALF
        for _ in range(3):
            assert instance.request("GET", "/v1/instances/me")[0] == 200
        assert network.asked.count(ROTATE) == 1 and engine.instances() == [instance.fingerprint]
    finally:
        engine.close()


def test_a_certificate_with_under_a_day_left_at_a_restart_is_replaced_then_and_its_successor_at_half(tmp_path):
    """A restarted instance renews with its key and can't tell how long the certificate was. Catches it taking what
    is left for the whole length: a certificate with hours left, not replaced until half of them had gone too."""
    engine = EngineStandIn(certificate_seconds=CERTIFICATE_SECONDS)
    network = Losing(engine.url)
    try:
        before = Instance(engine.url, key_file=tmp_path / "i.json", enrollment_token=engine.token())
        enrolled = before.request("GET", "/v1/instances/me")[1]["instanceFp"]  # type: ignore[index]
        restarted = Instance(engine.url, key_file=tmp_path / "i.json", send=network)
        assert restarted.request("GET", "/v1/instances/me")[0] == 200
        assert network.asked.count(ROTATE) == 1 and engine.instances() == [restarted.fingerprint]
        assert restarted.fingerprint != enrolled
        for _ in range(3):  # the new certificate it was given whole: replaced at half of it, not now
            assert restarted.request("GET", "/v1/instances/me")[0] == 200
        assert network.asked.count(ROTATE) == 1
    finally:
        engine.close()


def test_a_replacement_whose_answer_was_lost_is_finished_at_once_not_at_a_restart(engine, tmp_path):
    """The engine took the new key, and its answer never arrived. Catches an instance that goes on with the key the
    engine no longer knows, turned away (not_enrolled) until its process restarts."""
    network = Losing(engine.url)
    instance = Instance(engine.url, key_file=tmp_path / "i.json", enrollment_token=engine.token(), send=network)
    first = instance.identity["instanceFp"]
    network.lose.add(ROTATE)
    replaced = instance.rotate()  # no answer: the instance finds out which key the engine has
    assert replaced["instanceFp"] == instance.fingerprint != first and engine.instances() == [instance.fingerprint]
    assert instance.request("GET", "/v1/instances/me")[1]["instanceFp"] == instance.fingerprint  # type: ignore[index]


def test_a_replacement_lost_while_the_engine_went_quiet_is_finished_by_the_next_request(engine, tmp_path):
    """The engine took the new key; its answer was lost, and the engine couldn't be asked which key it has. The next
    request, turned away for the old key (not_enrolled) while the new one waits, finishes the replacement."""
    network = Losing(engine.url)
    instance = Instance(engine.url, key_file=tmp_path / "i.json", enrollment_token=engine.token(), send=network)
    first = instance.identity["instanceFp"]
    network.lose.add(ROTATE)
    network.then_drop = 1  # what it asks to find out (renewing with the current key) goes nowhere
    with pytest.raises(EngineUnavailable):
        instance.rotate()
    assert instance.fingerprint == first and instance.keys.has_next()
    status, me = instance.request("GET", "/v1/instances/me")
    assert status == 200 and me is not None and me["instanceFp"] == instance.fingerprint != first
    assert not instance.keys.has_next() and engine.instances() == [instance.fingerprint]


def test_a_replacement_the_engine_needs_before_a_request_is_finished_when_its_answer_is_lost(tmp_path):
    engine = EngineStandIn(certificate_seconds=CERTIFICATE_SECONDS)
    network = Losing(engine.url)
    try:
        clock = MovedClock()
        instance = Instance(
            engine.url, key_file=tmp_path / "i.json", enrollment_token=engine.token(), send=network, clock=clock
        )
        first = instance.identity["instanceFp"]
        clock.ahead = PAST_HALF
        network.lose.add(ROTATE)
        for _ in range(3):
            assert instance.request("GET", "/v1/instances/me")[0] == 200
        assert network.asked.count(ROTATE) == 1 and engine.instances() == [instance.fingerprint] != [first]
    finally:
        engine.close()


@pytest.mark.parametrize(
    "address",
    [
        "https://agent:S3CRET@policy.example",  # pragma: allowlist secret
        "https://:S3CRET@policy.example",
        "https://policy.example?token=S3CRET",
        "https://policy.example/?",
        "https://policy.example#S3CRET",
        "ftp://policy.example",
        "https://",
        "https://policy.example:port",
    ],
)
def test_an_engine_address_with_more_than_where_the_engine_is_is_refused_without_repeating_it(tmp_path, address):
    """Catches a user, password or token in the address taken, then logged and kept."""
    with pytest.raises(ValueError) as refused:
        Instance(address, key_file=tmp_path / "i.json")
    assert "S3CRET" not in str(refused.value) and "port" not in str(refused.value)


def test_an_instance_shows_where_its_engine_is_and_nothing_more(tmp_path):
    instance = Instance("https://policy.example:8443/under/a/path/", key_file=tmp_path / "i.json")
    assert instance.url == "https://policy.example:8443/under/a/path"
    assert repr(instance) == "Instance('https://policy.example:8443')"


def test_an_engine_s_answer_is_read_into_its_error():
    assert answered("GET", "/v1/x", 200, {"ok": True}) == (200, {"ok": True})
    with pytest.raises(EngineUnavailable):
        answered("GET", "/v1/x", 200, {"code": "rate_limited", "error": "slow down"})
    with pytest.raises(IntegrationError) as refused:
        answered("GET", "/v1/x", 403, {"code": "instrument_not_allowed", "error": "no"})
    assert refused.value.code == "instrument_not_allowed"
