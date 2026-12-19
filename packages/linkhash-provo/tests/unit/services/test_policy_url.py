"""policy(url=…): a policy a Provo policy engine decides, made by the engine's address (a stand-in engine, served
on this machine). What the engine knows this agent's instance by comes from policy() or from the config's policy
section; a policy of your own given with a URL is refused (TypeError); a setup the engine turns away raises where the
policy is made; and an engine that can't be reached makes a policy that refuses."""

import json
import logging
import os
import stat

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from linkhash.core import fingerprint_of
from support.policy_engine_stand_in import WALLET, PolicyEngine

from linkhash.provo import Decision, IntegrationError, LocalSigner, Policy, policy
from linkhash.provo.services import RemoteEngine, RemotePolicy

SIGNER = LocalSigner(bytes(range(32)))
ENROL = ("POST", "/v1/enrol")


@pytest.fixture
def engine():
    e = PolicyEngine(receipt_key=SIGNER)
    yield e
    e.close()


class Mine:
    """A decider of your own, which doesn't go with a URL."""

    def decide(self, request):
        return Decision("deny", ("mine",))


def test_a_policy_made_with_an_address_is_the_one_the_engine_holds(engine, tmp_path):
    """It is a RemotePolicy, named as the engine names its group's policy, with the instance enrolled under a key
    it made and keeps for its owner alone. Catches a URL that makes a local policy, or one named by the caller."""
    key_file = tmp_path / "keys" / "instance.json"
    limits = policy(
        url=engine.url, enrollment_token=engine.token(), instance_key=key_file, instrument="research-wallet"
    )
    assert isinstance(limits, RemotePolicy) and isinstance(limits, Policy) and isinstance(limits.engine, RemoteEngine)
    assert (limits.url, limits.policy_id) == (engine.url, "acme/research") and repr(
        limits
    ) == f"RemotePolicy({engine.url!r})"
    assert limits.left is None and limits.spent == {} and limits.held == {}  # the engine keeps the counts that decide
    assert engine.instances() == [engine_of(limits).instance.fingerprint]
    assert set(json.loads(key_file.read_text())) == {"seed"}
    if os.name == "posix":  # Windows has no owner-only mode bits
        assert stat.S_IMODE(key_file.stat().st_mode) == 0o600


class KeysElsewhere:
    """A store of the instance's keys outside any file: a stand-in for a KMS, which signs where it holds the key."""

    name = "kms:instance"

    def __init__(self):
        self.keys, self.signed = [Ed25519PrivateKey.generate()], 0

    def key(self):
        return self._signing(self.keys[0])

    def next_key(self):
        if len(self.keys) == 1:
            self.keys.append(Ed25519PrivateKey.generate())
        return self._signing(self.keys[1])

    def has_next(self):
        return len(self.keys) > 1

    def promote(self):
        self.keys = self.keys[1:]

    def _signing(self, held):
        store = self

        class Handle:
            def public_key(self):
                return held.public_key()

            def sign(self, data):
                store.signed += 1
                return held.sign(data)

        return Handle()


def test_an_instance_key_held_in_a_store_of_yours_is_the_one_the_engine_enrolls(engine, tmp_path):
    """instance_key= takes a store of the instance's keys (an InstanceKeys, such as a KMS's) in place of a file: the
    engine enrolls that store's key, the store signs, and no key file is written. Catches a key that can only be kept
    in a file."""
    store = KeysElsewhere()
    limits = policy(url=engine.url, enrollment_token=engine.token(), instance_key=store, instrument="research-wallet")
    assert engine.instances() == [fingerprint_of(store.keys[0].public_key())]
    assert engine_of(limits).instance.fingerprint == engine.instances()[0]
    assert store.signed >= 1 and list(tmp_path.iterdir()) == []


def test_a_policy_of_your_own_given_with_an_address_is_refused_naming_each(engine, tmp_path):
    """Limits, receipts, a decider of your own and an id written beside url= don't apply where the engine alone
    decides: policy() refuses them, naming each, before it asks the engine anything. Catches limits dropped without a
    word, and an instance enrolled for a call that fails."""
    with pytest.raises(
        TypeError, match=r"^policy\(\): policy_id=, max_per_tx=, budget=, receipts=, decider= don't apply"
    ):
        policy(  # pyright: ignore[reportCallIssue]: the mix is what is refused
            url=engine.url,
            enrollment_token=engine.token(),
            instance_key=tmp_path / "instance.json",
            instrument="research-wallet",
            policy_id="mine",
            max_per_tx={"USDC": "0.001"},
            budget={"USDC": "5"},
            receipts=[],
            decider=Mine(),
        )
    assert engine.instances() == []


def test_a_policy_given_only_what_the_engine_needs_says_who_decides(engine, tmp_path, caplog):
    """The log says who decides, at info, naming the engine's policy for this agent. Catches a warning on every
    correct use, which teaches people to stop reading them."""
    with caplog.at_level(logging.INFO, logger="linkhash.provo"):
        policy(
            url=engine.url,
            enrollment_token=engine.token(),
            instance_key=tmp_path / "i.json",
            instrument="research-wallet",
        )
    assert {r.levelno for r in caplog.records} == {logging.INFO}  # the instance's key made, its enrollment, who decides
    assert "the policy engine decides every payment under this policy" in caplog.text and engine.url in caplog.text
    assert 'policy "acme/research" of group "research", for agent "briefing-agent"' in caplog.text


def config_for(engine, tmp_path, **changed) -> dict:
    section = {
        "url": engine.url,
        "enrollment_token": {"env": "PROVO_ENROLLMENT_TOKEN"},
        "instance_key": "keys/instance.json",
        "instrument": "research-wallet",
        **changed,
    }
    return {"agent": {"name": "briefing-agent"}, "policy": {k: v for k, v in section.items() if v is not None}}


def test_the_config_s_policy_section_gives_what_policy_isn_t_given(engine, tmp_path, monkeypatch):
    """policy(url=…) alone: the token from where the section says it is, the key file beside the config, the
    instrument as written; found as setup() finds its config. Catches a section that's checked and never used."""
    monkeypatch.setenv("PROVO_ENROLLMENT_TOKEN", engine.token(uses=3))
    (tmp_path / "provo.json").write_text(json.dumps(config_for(engine, tmp_path)))
    named = policy(url=engine.url, config=tmp_path / "provo.json")
    assert named.policy_id == "acme/research" and (tmp_path / "keys" / "instance.json").is_file()

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "my-config.json").write_text(json.dumps(config_for(engine, tmp_path, instrument=dict(WALLET))))
    monkeypatch.setenv("PROVO_CONFIG", str(elsewhere / "my-config.json"))
    by_environment = policy(url=engine.url + "/")  # the same engine, written with a slash
    assert (elsewhere / "keys" / "instance.json").is_file() and engine_of(by_environment).instrument == WALLET

    monkeypatch.delenv("PROVO_CONFIG")
    here = tmp_path / "here"
    here.mkdir()
    (here / "provo.json").write_text(json.dumps(config_for(engine, tmp_path)))
    monkeypatch.chdir(here)
    in_this_folder = policy(url=engine.url, instance_key=tmp_path / "given.json")  # what policy() is given wins
    assert (tmp_path / "given.json").is_file() and not (here / "keys").exists()
    assert len(engine.instances()) == 3 and in_this_folder.policy_id == "acme/research"


def test_a_token_the_config_points_to_and_nobody_set_is_named_when_it_is_needed(engine, tmp_path, monkeypatch):
    """The instance has to enrol, and the variable the config names for its token isn't set: the error names the
    field and the variable. Catches a missing secret reported as the engine's refusal of something else."""
    monkeypatch.delenv("PROVO_ENROLLMENT_TOKEN", raising=False)
    (tmp_path / "provo.json").write_text(json.dumps(config_for(engine, tmp_path)))
    with pytest.raises(
        ValueError, match="policy.enrollment_token: the environment variable PROVO_ENROLLMENT_TOKEN isn't set"
    ):
        policy(url=engine.url, config=tmp_path / "provo.json")
    assert ENROL not in engine.received


def test_a_section_written_for_another_engine_is_never_used_for_this_one(engine, tmp_path, monkeypatch):
    """The section's token was issued for the engine the section names: a policy for another address gets none of
    it (the library passes it only to the engine it names), and says so. Catches an enrollment token posted to an
    engine it wasn't issued for."""
    other = PolicyEngine()
    try:
        monkeypatch.setenv("PROVO_ENROLLMENT_TOKEN", engine.token())
        (tmp_path / "provo.json").write_text(json.dumps(config_for(engine, tmp_path)))
        with pytest.raises(ValueError, match="needs instance_key and instrument") as missing:
            policy(url=other.url, config=tmp_path / "provo.json")
        assert "No config's policy section is for this engine." in str(missing.value)
        with pytest.raises(IntegrationError, match="was given no enrollment token"):
            policy(
                url=other.url,
                config=tmp_path / "provo.json",
                instance_key=tmp_path / "i.json",
                instrument="research-wallet",
            )
        assert ENROL not in other.received and engine.received == []
    finally:
        other.close()


def test_a_policy_says_what_it_still_needs_and_where_to_write_it(engine, tmp_path, monkeypatch):
    """Catches an error that names a missing setting without saying what it is or where it goes."""
    monkeypatch.chdir(tmp_path)  # no config here, and none named
    monkeypatch.delenv("PROVO_CONFIG", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    with pytest.raises(ValueError) as nothing:
        policy(url=engine.url)
    said = str(nothing.value)
    assert f"policy(url={engine.url!r}) needs instance_key and instrument" in said
    assert "the file this instance makes and keeps its key in" in said and "what pays, as the engine names it" in said
    assert '"policy": {"url": ..., "enrollment_token": ..., "instance_key": ..., "instrument": ...}' in said
    with pytest.raises(ValueError, match="needs instrument:"):
        policy(url=engine.url, instance_key=tmp_path / "i.json")
    assert engine.received == []  # nothing was asked of the engine for a policy that couldn't be made


@pytest.mark.parametrize(
    "given, says",
    [
        ({"instrument": "research-wallet"}, r"^policy\(\): instrument= doesn't apply with a policy of your own"),
        ({"instance_key": "keys/instance.json"}, r"^policy\(\): instance_key= doesn't apply with a policy of your own"),
        ({"enrollment_token": "linkhash-enrol.g.a.s"}, r"^policy\(\): enrollment_token= doesn't apply with a policy"),
        ({"config": "provo.json"}, r"^policy\(\): config= doesn't apply with a policy of your own \(no url=\)$"),
    ],
)
def test_what_goes_with_an_address_is_refused_without_one(given, says):
    """Catches a policy that looks like the engine's, and is a local one: url= left out by mistake."""
    with pytest.raises(TypeError, match=says):
        policy(policy_id="trip", max_per_tx={"USD": "50"}, **given)


@pytest.mark.parametrize(
    "address",
    [
        "policy.example.com",
        "ftp://policy.example.com",
        "https://agent:made-up-password@policy.example.com",  # pragma: allowlist secret (made up: it must not be shown)
        "https://policy.example.com/?token=made-up-password",
        "https://policy.example.com/#made-up-password",
        "https://policy.example.com:port",
        "https://",
        " https://policy.example.com",
        5,
    ],
)
def test_an_address_is_the_engine_s_address_and_nothing_else(address, tmp_path):
    """The address is logged, and names the policy on a receipt until the engine has: a user, a password, a query
    or a fragment in it is refused, and never repeated. Catches a credential in a URL reaching a log or a receipt."""
    with pytest.raises(ValueError) as refused:
        policy(url=address, instance_key=tmp_path / "i.json", instrument="research-wallet")
    said = str(refused.value)
    assert said.startswith("policy(url=): the policy engine's address, as a full URL and nothing else")
    assert "made-up-password" not in said


@pytest.mark.parametrize(
    "given, says",
    [
        ({"instrument": ""}, "instrument: got '': an instrument's id at the policy engine"),
        ({"instrument": {"address": "0xab"}}, "instrument: got a dict"),
        ({"instrument": {"bank": "main"}}, "instrument: unknown bank: an instrument, or one for each rail"),
        ({"instance_key": 7}, "instance_key: the file this instance keeps its key in"),
        ({"instance_key": object()}, "or a store of its keys (a linkhash.core.services.InstanceKeys"),
        ({"enrollment_token": 7}, "enrollment_token: the token an operator issued for this agent"),
    ],
)
def test_what_policy_is_given_for_the_engine_is_checked_before_the_engine_is_asked(engine, tmp_path, given, says):
    """Catches a setting of the wrong kind being sent on, to come back as the engine's refusal of something else."""
    whole = {"instance_key": tmp_path / "i.json", "instrument": "research-wallet", **given}
    with pytest.raises(ValueError, match=says.replace("(", r"\(")):
        policy(url=engine.url, **whole)
    assert engine.received == []


def test_a_setup_the_engine_turns_away_raises_where_the_policy_is_made(engine, tmp_path):
    """A token the engine never issued, or one already used by another key: IntegrationError with the engine's
    code, at policy(), not at the first payment. Catches a wrong setup found out only when a payment is refused."""
    with pytest.raises(IntegrationError, match="enrolment token isn't valid") as unknown:
        policy(
            url=engine.url,
            enrollment_token="linkhash-enrol.research.briefing-agent.0000",
            instance_key=tmp_path / "a.json",
            instrument="research-wallet",
        )
    assert unknown.value.code == "not_enrolled"
    once = engine.token()
    policy(url=engine.url, enrollment_token=once, instance_key=tmp_path / "b.json", instrument="research-wallet")
    with pytest.raises(IntegrationError, match="enrolment token isn't valid"):  # one use, and it's used
        policy(url=engine.url, enrollment_token=once, instance_key=tmp_path / "c.json", instrument="research-wallet")
    assert len(engine.instances()) == 1


def test_an_enrolled_instance_makes_its_policy_again_with_no_token(engine, tmp_path):
    """The agent restarts: the key file is all it needs. Catches a token asked for (or read) on every start."""
    key_file = tmp_path / "instance.json"

    def never():
        raise AssertionError("the token isn't read once the instance is enrolled")

    first = policy(url=engine.url, enrollment_token=engine.token(), instance_key=key_file, instrument="research-wallet")
    for token in (None, never):
        again = policy(url=engine.url, enrollment_token=token, instance_key=key_file, instrument="research-wallet")
        assert engine_of(again).instance.fingerprint == engine_of(first).instance.fingerprint
    assert engine.received.count(ENROL) == 1 and len(engine.instances()) == 1


def test_an_engine_that_can_t_be_reached_is_logged_and_the_policy_is_made(engine, tmp_path, caplog):
    """The agent starts while its engine is down: policy() doesn't raise, says so at warning, and names the policy
    by the engine's address until the engine has named its own. Catches an agent that can't start, though it had
    nothing to pay yet."""
    engine.down = True
    with caplog.at_level(logging.WARNING, logger="linkhash.provo"):
        limits = policy(
            url=engine.url,
            enrollment_token=engine.token(),
            instance_key=tmp_path / "i.json",
            instrument="research-wallet",
        )
    assert isinstance(limits, RemotePolicy) and limits.policy_id == engine.url
    assert (
        "the policy engine couldn't be reached" in caplog.text
        and "refuses every payment until the engine answers" in caplog.text
    )
    engine.down = False
    assert limits.engine.policy_id == "acme/research" == limits.policy_id  # asked again: it answers, and is named


def test_plain_http_off_this_machine_is_warned_about_not_refused(engine, tmp_path, caplog, offline):
    """An engine reached over plain HTTP at an address that isn't this machine's own: a warning that says what
    crosses the network unencrypted, and the policy is made. None for this machine's own address. 0.0.0.0 isn't a
    loopback address: the offline guard refuses its lookup, and the policy is made all the same. Catches the warning
    lost, or raised on localhost."""
    port = engine.url.rsplit(":", 1)[1]
    with caplog.at_level(logging.WARNING, logger="linkhash.provo"):
        policy(
            url=engine.url,
            enrollment_token=engine.token(),
            instance_key=tmp_path / "a.json",
            instrument="research-wallet",
        )
        assert caplog.text == ""
        policy(
            url=f"http://0.0.0.0:{port}",
            enrollment_token=engine.token(),
            instance_key=tmp_path / "b.json",
            instrument="research-wallet",
        )
    assert f"http://0.0.0.0:{port} is plain HTTP" in caplog.text and "cross the network unencrypted" in caplog.text
    assert len(engine.instances()) == 1
    assert offline == ["0.0.0.0"]  # its lookup refused by the guard, as an unreachable engine
    offline.clear()


def test_decision_keys_are_every_key_the_engine_signed_verdicts_with(engine, tmp_path):
    """After the engine replaces its key, receipts decided before still check: their tokens were signed with the key
    it retired. Catches decision_keys() giving the active key alone."""
    limits = policy(
        url=engine.url, enrollment_token=engine.token(), instance_key=tmp_path / "i.json", instrument="research-wallet"
    )
    before = engine_of(limits).decision_keys()
    assert len(before) == 1
    engine.replace_decisions_key()
    after = engine_of(limits).decision_keys()
    assert set(before) < set(after) and len(after) == 2
    assert all(fingerprint_of(k) == fp for fp, k in after.items())


def engine_of(limits):
    """The engine's client of a policy made with the engine's address."""
    assert isinstance(limits, RemotePolicy)
    return limits.engine
