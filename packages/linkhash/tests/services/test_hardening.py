"""What the engine's client does when things around it go wrong, and how it is heard and shut down: an instance's
key file changed whole, by one writer at a time; a service's answer checked
where it arrives; the connections' keeper thread ending when nothing is in use; and what its logger tells."""

import json
import logging
import os
import threading

import pytest
from cryptography.hazmat.primitives import serialization

from linkhash.core.errors import EngineUnavailable, PolicyServiceError
from linkhash.core.services import Instance, KeyFile
from linkhash.core.services.protocol import Engine, http_sender

TOKEN = "linkhash-enrol.research.briefing-agent.s3cret"
IDENTITY = {"jwt": "a.b.c", "expiresAt": 4_000_000_000, "instanceFp": "x", "group": "research",
            "agent": "briefing-agent", "policyId": "acme/research",
            "certifiedUntil": "2096-01-01T00:00:00Z"}  # fmt: skip
RAW = (serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def test_threads_that_first_ask_for_the_key_together_make_one_key(tmp_path):
    """Catches a read-then-write with nothing held: each thread made a seed, and the last one written won, so a
    thread could sign with a key the file no longer held."""
    keys, made, together = KeyFile(tmp_path / "instance.json"), [], threading.Barrier(8)

    def ask():
        together.wait()
        made.append(keys.key().public_key().public_bytes(*RAW))

    threads = [threading.Thread(target=ask) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(made)) == 1 and made[0] == keys.key().public_key().public_bytes(*RAW)


def test_a_process_that_finds_another_making_the_key_waits_for_it(tmp_path):
    """Another process holds the key file's lock while it makes the key: here, a lock held on it by hand, which holds
    off a thread of this process as it would another one. Catches a key made without waiting: two processes started
    together would each make one, and one of them sign with a key the file no longer holds."""
    fcntl = pytest.importorskip("fcntl")  # Windows has none, and the library no lock there
    path, made = tmp_path / "instance.json", []
    other = os.open(tmp_path / "instance.json.lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(other, fcntl.LOCK_EX)
        waiting = threading.Thread(target=lambda: made.append(KeyFile(path).key()), daemon=True)
        waiting.start()
        waiting.join(0.5)
        assert made == [] and not path.exists()
        path.write_text(json.dumps({"seed": "11" * 32}))  # the other process made it
    finally:
        os.close(other)  # which lets the lock go
    waiting.join(30)
    assert [key.private_bytes_raw().hex() for key in made] == ["11" * 32]


@pytest.mark.parametrize("held", ["not json", "[]", '{"seed": "zz"}', '{"seed": 7}', '{"seed": "' + "11" * 31 + '"}'])
def test_a_file_that_isn_t_a_key_file_is_refused_and_left_as_it_is(tmp_path, held):
    path = tmp_path / "instance.json"
    path.write_text(held)
    with pytest.raises(ValueError, match="not an instance's key file") as refused:
        KeyFile(path).key()
    assert path.read_text() == held and held not in str(refused.value)


def test_the_key_is_written_through_a_file_made_afresh_never_through_a_link_left_in_its_place(tmp_path):
    """A <file>.new left behind (a write stopped part way) is removed, and one that is a link to elsewhere is never
    written through: the key lands in the key file only, readable by its owner alone (on POSIX, by its mode;
    Windows keeps who may read a file in ACLs, not in its mode)."""
    path, elsewhere = tmp_path / "instance.json", tmp_path / "elsewhere.json"
    elsewhere.write_text("someone else's")
    (tmp_path / "instance.json.new").symlink_to(elsewhere)
    key = KeyFile(path).key()
    assert elsewhere.read_text() == "someone else's" and not (tmp_path / "instance.json.new").exists()
    assert set(json.loads(path.read_text())) == {"seed"} and KeyFile(path).key().public_key() == key.public_key()
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    (tmp_path / "instance.json.new").write_text("half a write")
    KeyFile(path).next_key()
    assert KeyFile(path).has_next() and not (tmp_path / "instance.json.new").exists()


def test_a_rotation_finished_twice_changes_nothing_the_second_time(tmp_path):
    path = tmp_path / "instance.json"
    path.write_text(json.dumps({"seed": "11" * 32, "next": "22" * 32}))
    keys = KeyFile(path)
    keys.promote()
    keys.promote()  # another holder of the file had finished it already
    assert json.loads(path.read_text()) == {"seed": "22" * 32} and not keys.has_next()
    assert not list(tmp_path.glob("*.new"))  # written beside it, then moved into its place


# ---- a service's answers -------------------------------------------------------------------


@pytest.mark.parametrize(
    "wrong",
    [
        {**IDENTITY, "jwt": None},
        {**IDENTITY, "expiresAt": "soon"},
        {**IDENTITY, "certifiedUntil": "one day"},
        {k: v for k, v in IDENTITY.items() if k != "certifiedUntil"},
    ],
)
def test_an_enrolment_answered_with_what_isn_t_an_identity_is_refused_where_it_arrives(tmp_path, wrong):
    """Catches an answer kept as it came: the missing field surfaced later as a KeyError, mid-payment."""

    def engine(method, path, data, headers):
        if path == "/v1/enrol":
            return 200, wrong
        if path == "/v1/instances/challenge":
            return 403, {"error": "this instance isn't enrolled", "code": "not_enrolled"}
        raise AssertionError(path)

    instance = Instance("https://policy.example.com", key_file=tmp_path / "i.json", enrollment_token=TOKEN, send=engine)
    with pytest.raises(PolicyServiceError, match="isn't an instance's identity"):
        _ = instance.identity


def test_a_renewal_s_challenge_that_isn_t_one_is_refused(tmp_path):
    instance = Instance("https://policy.example.com", key_file=tmp_path / "i.json", send=lambda *a: (200, {}))
    with pytest.raises(PolicyServiceError, match="no challenge to sign"):
        _ = instance.identity


@pytest.mark.parametrize(
    "published",
    [
        {"keys": [{"use": "decisions", "status": "active", "x": "AAAA"}]},  # no id
        {"keys": [{"use": "decisions", "status": "active", "kid": "k", "x": "AAAA"}]},  # not an Ed25519 key
        {"keys": [{"use": "decisions", "status": "active", "kid": "k", "x": 7}]},
    ],
)
def test_a_published_key_that_can_t_be_read_is_said_so(tmp_path, published):
    def engine(method, path, data, headers):
        if path == "/v1/instances/challenge":
            return 200, {"challenge": "c"}
        return 200, published if path == "/v1/jwks" else IDENTITY

    instance = Instance("https://policy.example.com", key_file=tmp_path / "i.json", send=engine)
    with pytest.raises(PolicyServiceError, match="published a key that can't be read"):
        Engine(instance).decision_keys()


def test_keys_listed_as_what_isn_t_a_list_are_no_keys(tmp_path):
    def engine(method, path, data, headers):
        if path == "/v1/instances/challenge":
            return 200, {"challenge": "c"}
        return 200, {"keys": "none", "other": [7]} if path == "/v1/jwks" else IDENTITY

    instance = Instance("https://policy.example.com", key_file=tmp_path / "i.json", send=engine)
    assert Engine(instance).decision_keys() == {}


# ---- its logger ---------------------------------------------------------------------------


def test_an_enrolment_is_told_on_the_library_s_logger_without_its_token_or_its_key(tmp_path, caplog):

    def engine(method, path, data, headers):
        if path == "/v1/instances/challenge":
            return 403, {"error": "this instance isn't enrolled", "code": "not_enrolled"}
        return 200, IDENTITY

    instance = Instance("https://policy.example.com", key_file=tmp_path / "i.json", enrollment_token=TOKEN, send=engine)
    with caplog.at_level(logging.INFO, logger="linkhash.core"):
        _ = instance.identity
    said = [r.getMessage() for r in caplog.records if r.name == "linkhash.core"]
    assert any("enrolled at the policy engine as agent briefing-agent of group research" in line for line in said)
    assert any("made this instance's key" in line for line in said)
    seed = json.loads((tmp_path / "i.json").read_text())["seed"]
    assert not any(TOKEN in line or "s3cret" in line or seed in line for line in said)


def test_a_service_that_can_t_be_reached_is_said_at_debug_and_raised(caplog):
    send = http_sender("http://127.0.0.1:9", 0.5)
    with caplog.at_level(logging.DEBUG, logger="linkhash.core"), pytest.raises(EngineUnavailable):
        send("GET", "/v1/jwks?secret=1", None, {"Authorization": "Bearer the-jwt"})
    [line] = [r.getMessage() for r in caplog.records if r.name == "linkhash.core" and "no answer" in r.getMessage()]
    assert "GET /v1/jwks: no answer" in line and "secret" not in line and "the-jwt" not in line
