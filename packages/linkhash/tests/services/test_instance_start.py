"""How an instance gets its first JWT when its key file was left mid-rotation (seed and next both there). The key
the engine certified is never written over on a guess: the next key takes its place only once the engine has taken
it, and whatever else the engine (or something in its way) turns a renewal away for is raised as it is. The engine is
stood in for by a function that knows which keys are enrolled."""

import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from linkhash.core import fingerprint_of
from linkhash.core.errors import IntegrationError
from linkhash.core.services import Instance

TOKEN = "linkhash-enrol.research.briefing-agent.s3cret"


def fingerprint(seed_hex: str) -> str:
    return fingerprint_of(Ed25519PrivateKey.from_private_bytes(bytes.fromhex(seed_hex)).public_key())


class Engine:
    """Stands in for the engine: renews the keys it knows, enrols any key, and says not_enrolled of the rest.
    refusing: what it answers every renewal with instead (a status and a body), when set."""

    def __init__(self, known=(), refusing=None):
        self.known, self.refusing, self.asked = set(known), refusing, []

    def _identity(self, fp: str) -> dict:
        return {"jwt": "a.b.c", "expiresAt": 4_000_000_000, "instanceFp": fp, "group": "research",
                "agent": "briefing-agent", "policyId": "acme/research",
                "certifiedUntil": "2096-01-01T00:00:00Z"}  # fmt: skip

    def __call__(self, method, path, data, headers):
        body = json.loads(data)
        self.asked.append(path)
        if path == "/v1/enrol":
            fp = fingerprint_of(Ed25519PublicKey.from_public_bytes(bytes.fromhex(body["statement"]["body"]["key"])))
            self.known.add(fp)
            return 200, self._identity(fp)
        if self.refusing is not None:
            return self.refusing
        if path == "/v1/instances/challenge":
            return 200, {"challenge": body["instanceFp"]}
        if body["challenge"] in self.known:
            return 200, self._identity(body["challenge"])
        return 403, {"error": "this instance isn't enrolled", "code": "not_enrolled"}


@pytest.fixture
def mid_rotation(tmp_path):
    """A key file left mid-rotation: (its path, what it holds)."""
    path = tmp_path / "instance.json"
    held = {"seed": "11" * 32, "next": "22" * 32}
    path.write_text(json.dumps(held))
    return path, held


@pytest.mark.parametrize(
    "refusal",
    [
        (401, {"error": "the request's time is too far from the engine's", "code": "bad_signature"}),  # a clock off
        (404, {"error": "no such page"}),  # a proxy's answer, with no code of the engine's
        (404, None),
    ],
)
def test_a_renewal_turned_away_for_anything_but_an_unknown_key_is_raised_and_the_keys_are_kept(mid_rotation, refusal):
    """Catches a start that takes any refusal for "the engine rotated": it wrote the next key over the certified
    one, and then said only "not enrolled"."""
    path, held = mid_rotation
    engine = Engine(known={fingerprint(held["seed"])}, refusing=refusal)
    instance = Instance("https://policy.example.com", key_file=path, enrollment_token=TOKEN, send=engine)
    with pytest.raises(IntegrationError) as turned_away:
        _ = instance.identity
    assert turned_away.value.code == (refusal[1] or {}).get("code")  # the engine's own answer, not "not_enrolled"
    assert json.loads(path.read_text()) == held and "/v1/enrol" not in engine.asked
    engine.refusing = None  # the clock is put right: the certified key still renews
    assert instance.identity["instanceFp"] == fingerprint(held["seed"])
    assert json.loads(path.read_text()) == held


def test_a_rotation_the_engine_made_and_this_side_never_heard_of_is_finished(mid_rotation):
    path, held = mid_rotation
    engine = Engine(known={fingerprint(held["next"])})
    instance = Instance("https://policy.example.com", key_file=path, send=engine)
    assert instance.identity["instanceFp"] == fingerprint(held["next"]) == instance.fingerprint
    assert json.loads(path.read_text()) == {"seed": held["next"]} and "/v1/enrol" not in engine.asked


def test_the_next_key_turned_away_for_anything_but_being_unknown_is_raised_and_the_keys_are_kept(mid_rotation):
    path, held = mid_rotation

    class NextTurnedAway(Engine):
        def __call__(self, method, path, data, headers):
            if json.loads(data).get("challenge") == fingerprint(held["next"]):
                return 401, {"error": "that challenge has expired"}
            return super().__call__(method, path, data, headers)

    engine = NextTurnedAway(known={fingerprint(held["next"])})
    instance = Instance("https://policy.example.com", key_file=path, enrollment_token=TOKEN, send=engine)
    with pytest.raises(IntegrationError, match="challenge has expired"):
        _ = instance.identity
    assert json.loads(path.read_text()) == held and "/v1/enrol" not in engine.asked


def test_with_neither_key_known_the_instance_enrols_and_writes_over_nothing(mid_rotation):
    path, held = mid_rotation
    engine = Engine()
    instance = Instance("https://policy.example.com", key_file=path, enrollment_token=TOKEN, send=engine)
    assert instance.identity["instanceFp"] == fingerprint(held["seed"])  # enrolled with the key it has
    assert json.loads(path.read_text()) == held and engine.asked[-1] == "/v1/enrol"


def test_an_instance_never_enrolled_still_enrols_on_first_use(tmp_path):
    engine = Engine()
    instance = Instance("https://policy.example.com", key_file=tmp_path / "k.json", enrollment_token=TOKEN, send=engine)
    assert instance.identity["instanceFp"] == instance.fingerprint and engine.asked[-1] == "/v1/enrol"
