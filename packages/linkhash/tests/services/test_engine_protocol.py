"""The client of a policy engine against a stand-in answering as the protocol says: an action put to it, its signed
verdict checked, the engine's keys read without signing, an ask waited on, and an engine served under a path."""

import asyncio
import logging
import time

import pytest
from service_stand_ins.engine import EngineStandIn

from linkhash.core import canonicalize, sha256_hex_prefixed
from linkhash.core.errors import EngineUnavailable, IntegrationError, PolicyServiceError
from linkhash.core.services import Instance, KeyFile
from linkhash.core.services.protocol import Engine, RemoteVault, asked, http_sender, wait_for_answer

ACTION = {"tool": "search", "query": "weather"}


@pytest.fixture
def engine():
    served = EngineStandIn()
    yield served
    served.close()


def instance_at(engine: EngineStandIn, tmp_path, name: str = "instance.json") -> Instance:
    return Instance(engine.url, key_file=tmp_path / name, enrollment_token=engine.token())


def put(client: Engine, key: str = "k1", action: dict | None = None, dry_run: bool = False):
    action = action or ACTION
    hashed = sha256_hex_prefixed(canonicalize(action))
    return client.evaluate(
        capability="research-tool", action=action, action_hash=hashed, idempotency_key=key, dry_run=dry_run
    )


def test_a_verdict_is_the_engine_s_signed_answer_for_this_action(engine, tmp_path):
    instance = instance_at(engine, tmp_path)
    client = Engine(instance, domain="test")
    answer, claims = put(client)
    assert answer["kind"] == "allow" and claims["decisionId"] == answer["decisionId"]
    assert claims["instanceFp"] == instance.fingerprint and claims["domain"] == "test"
    assert client.policy_id == client.known_policy_id == engine.policy_id
    assert engine.evaluated == [
        {"idempotencyKey": "k1", "capability": "research-tool", "dryRun": False, "action": ACTION}
    ]


def test_the_engine_s_keys_are_read_without_signing_and_without_enrolling(engine, tmp_path):
    """GET /v1/jwks is open: reading the engine's keys sends no credentials, so a reader of receipts needs no
    enrollment. Catches the keys asked for as a signed request, which enrolls first."""
    instance = Instance(engine.url, key_file=tmp_path / "instance.json")  # no enrollment token: it can't enroll
    keys = Engine(instance).decision_keys()
    assert [k.kid for k in keys.history] and engine.instances() == []
    assert [path for _, path in engine.received] == ["/v1/jwks"]


def test_a_verdict_not_signed_with_a_key_the_engine_publishes_is_refused(engine, tmp_path):
    client = Engine(instance_at(engine, tmp_path))
    engine.forged = True
    with pytest.raises(PolicyServiceError, match="isn't signed by the engine's key"):
        put(client)


@pytest.mark.parametrize(
    "member, claim, other",
    [
        ("kind", "kind", "allow"),
        ("decisionId", "decisionId", "dec_other"),
        ("policyMode", "policyMode", "shadow"),
        ("policyId", "policyId", "acme/other"),
        ("policyVersion", "policyVer", 99),
    ],
)
def test_a_refusal_relabelled_on_the_way_is_refused(engine, tmp_path, member, claim, other):
    """The answer beside the signed token is unsigned. Catches any of its members taken as it says when the token says
    otherwise: a refusal read as "allow" first of all."""
    real = http_sender(engine.url, 5.0)

    def relabelling(method, path, body, headers):
        status, answer = real(method, path, body, headers)
        return status, {**answer, member: other} if path == "/v1/evaluate" else answer

    engine.refuse = "over_the_cap"
    assert put(Engine(instance_at(engine, tmp_path)))[0]["kind"] == "deny"  # as the engine answers it
    on_the_way = Instance(
        engine.url, key_file=tmp_path / "other.json", enrollment_token=engine.token(), send=relabelling
    )
    with pytest.raises(PolicyServiceError, match=f"the decision token's {claim} isn't this action's"):
        put(Engine(on_the_way))


def test_a_verdict_given_to_another_instance_is_refused(engine, tmp_path):
    """Catches one agent's approval, signed by the engine and for the same action, taken by another agent."""
    answer, claims = put(Engine(instance_at(engine, tmp_path)))
    other = Engine(instance_at(engine, tmp_path, "other.json"))
    with pytest.raises(PolicyServiceError, match="instanceFp"):
        other.check(answer, claims["actionHash"])


def test_a_verdict_for_another_domain_or_action_is_refused(engine, tmp_path):
    instance = instance_at(engine, tmp_path)
    with pytest.raises(PolicyServiceError, match="domain"):
        put(Engine(instance, domain="payments"))
    answer, _ = put(Engine(instance), key="k2")
    with pytest.raises(PolicyServiceError, match="actionHash"):
        Engine(instance).check(answer, "sha256:" + "11" * 32)
    with pytest.raises(PolicyServiceError, match="unreadable"):
        Engine(instance).check({**answer, "token": "not.a token"}, "sha256:" + "11" * 32)


def test_a_verdict_whose_token_ran_out_is_refused(engine, tmp_path):
    instance = instance_at(engine, tmp_path)
    client = Engine(instance)
    answer, claims = put(client)
    stale = dict(claims, exp=claims["exp"] - 3600)
    token = engine.signed(stale)
    with pytest.raises(PolicyServiceError, match="expired"):
        client.check({**answer, "token": token}, claims["actionHash"])


@pytest.mark.parametrize("seconds_ago", [0, 60, None])
def test_a_verdict_ends_when_its_token_says_give_or_take_ten_seconds(engine, tmp_path, seconds_ago):
    """Two clocks may differ by a few seconds, so a token that ended this second still counts. Catches a wider margin,
    which takes an approval a minute after its end, and a token that names no end taken as one that never ends."""
    client = Engine(instance_at(engine, tmp_path))
    answer, claims = put(client)
    ends = {k: v for k, v in claims.items() if k != "exp"}
    if seconds_ago is not None:
        ends["exp"] = int(time.time()) - seconds_ago
    answer = {**answer, "token": engine.signed(ends)}
    if seconds_ago == 0:
        assert client.check(answer, claims["actionHash"]) == ends
        return
    with pytest.raises(PolicyServiceError, match="expired"):
        client.check(answer, claims["actionHash"])


def test_a_replaced_key_is_read_again_and_stays_in_the_history(engine, tmp_path):
    client = Engine(instance_at(engine, tmp_path))
    put(client)
    engine.replace_decisions_key()
    _, claims = put(client, key="k2")  # signed with a key it hadn't read: it reads them again
    history = client.decision_keys()
    assert [k.active for k in history.history] == [False, True] and claims["iss"] in {k.kid for k in history.history}


@pytest.mark.parametrize("read_before", [False, True])
def test_a_retired_key_checks_no_fresh_verdict(engine, tmp_path, read_before):
    """The engine still publishes a key it retired, for the receipts signed with it. Catches a verdict signed with one
    accepted for a new payment: by a client that reads the keys for the first time, or by one that read them while the
    key was active, and again when a verdict was signed with the next."""
    client = Engine(instance_at(engine, tmp_path))
    answer, claims = put(client)
    lasting = {**answer, "token": engine.signed({**claims, "exp": claims["exp"] + 3600})}  # by the key now active
    client.check(lasting, claims["actionHash"])
    engine.replace_decisions_key()
    if read_before:
        put(client, key="k2")  # signed with the new key, which it hadn't read
    else:
        client = Engine(Instance(engine.url, key_file=tmp_path / "instance.json"))
    with pytest.raises(PolicyServiceError, match="signed by a key the engine doesn't publish"):
        client.check(lasting, claims["actionHash"])


def test_an_engine_that_can_t_answer_is_unavailable_and_a_wrong_integration_is_an_error(engine, tmp_path):
    client = Engine(instance_at(engine, tmp_path))
    put(client)
    engine.down = True
    with pytest.raises(EngineUnavailable):
        put(client, key="k2")
    engine.down = False
    with pytest.raises(IntegrationError) as refused:
        client.evaluate(capability="no-such", action=ACTION, action_hash="sha256:" + "00" * 32, idempotency_key="k3")
    assert refused.value.code == "instrument_not_allowed"


def test_an_engine_that_can_t_publish_its_keys_is_unavailable(engine, tmp_path):
    client = Engine(instance_at(engine, tmp_path))
    engine.down = True
    with pytest.raises(EngineUnavailable, match="jwks"):
        client.decision_keys()


def test_an_awaited_verdict_is_the_same(engine, tmp_path):
    client = Engine(instance_at(engine, tmp_path))
    hashed = sha256_hex_prefixed(canonicalize(ACTION))
    answer, claims = asyncio.run(
        client.aevaluate(capability="research-tool", action=ACTION, action_hash=hashed, idempotency_key="k1")
    )
    assert answer["kind"] == "allow" and claims["actionHash"] == hashed


def test_a_dry_run_awaited_or_not_is_asked_as_one_and_counts_nothing(engine, tmp_path):
    """Catches a quote sent as a real action, which the engine counts against the caps."""
    client = Engine(instance_at(engine, tmp_path))
    put(client, dry_run=True)
    hashed = sha256_hex_prefixed(canonicalize(ACTION))
    asyncio.run(
        client.aevaluate(
            capability="research-tool", action=ACTION, action_hash=hashed, idempotency_key="k2", dry_run=True
        )
    )
    assert [body["dryRun"] for body in engine.evaluated] == [True, True] and engine.approved == []


def test_an_ask_is_waited_on_until_a_person_answers(engine, tmp_path):
    instance = instance_at(engine, tmp_path)
    engine.ask_every = True
    answer, _ = put(Engine(instance))
    ask_id = answer["approval"]["askId"]
    assert answer["kind"] == "ask" and asked(instance, answer["decisionId"])["state"] == "waiting"
    engine.answer_once_waited_for(approve=True)
    assert wait_for_answer(instance, ask_id, timeout=10) == "approved"
    again, _ = put(Engine(instance), key="k2")
    assert again["kind"] == "allow"
    engine.answer(approve=False, ask_id=put(Engine(instance), key="k3")[0]["approval"]["askId"])
    assert put(Engine(instance), key="k4")[0]["reasons"] == ["approval_refused"]


def test_waiting_on_an_engine_that_can_t_answer_counts_as_waiting(engine, tmp_path):
    instance = instance_at(engine, tmp_path)
    engine.ask_every = True
    answer, _ = put(Engine(instance))
    engine.down = True
    times = iter([0.0, 0.0, 0.5, 0.5, 0.6, 5.0, 5.0, 5.0])
    pauses = []
    assert wait_for_answer(instance, answer["approval"]["askId"], 1, clock=lambda: next(times), sleep=pauses.append)
    assert pauses == [0.5]


def test_waiting_for_an_answer_takes_no_longer_than_asked_when_the_engine_holds_the_call_too_long(engine, tmp_path):
    """The engine holds the call far past the wait asked for. Catches the call waited on for the longest any hold may
    take (75 s), whatever the caller asked for."""
    instance = Instance(engine.url, key_file=tmp_path / "i.json", enrollment_token=engine.token(), timeout=0.5)
    engine.ask_every = True
    answer, _ = put(Engine(instance))
    engine.overstays = 30
    began = time.monotonic()
    assert wait_for_answer(instance, answer["approval"]["askId"], timeout=1) == "waiting"
    assert time.monotonic() - began < 4


@pytest.mark.parametrize("about", ["ask_1\n", "ask_1/../me", "", "a" * 129, None])
def test_an_ask_s_id_is_exactly_an_id(engine, tmp_path, about):
    """Catches an id with more in it, a line's end included, asked of the engine as part of an address."""
    instance = instance_at(engine, tmp_path)
    with pytest.raises(IntegrationError, match="isn't an ask"):
        asked(instance, about)
    assert engine.received == []


def test_an_ask_that_isn_t_this_agent_s_is_an_error(engine, tmp_path):
    instance = instance_at(engine, tmp_path)
    with pytest.raises(IntegrationError) as refused:
        asked(instance, "ask_unknown")
    assert refused.value.code == "no_such_ask"
    with pytest.raises(IntegrationError, match="isn't an ask"):
        asked(instance, "../v1/evaluate")


def test_an_engine_served_under_a_path_is_signed_for_with_its_path(tmp_path):
    """A path in the engine's address is sent, and signed, in front of each request's path: an engine behind a proxy
    that passes the path on checks the signature over the path it was sent. Catches the path signed without it."""
    engine = EngineStandIn(prefix="/policy")
    try:
        instance = instance_at(engine, tmp_path)
        status, me = instance.request("GET", "/v1/instances/me")
        assert (
            status == 200
            and me is not None
            and me["instanceFp"] == instance.fingerprint
            and me["policyId"] == engine.policy_id
        )
        assert put(Engine(instance))[0]["kind"] == "allow"
        assert ("GET", "/policy/v1/instances/me") in engine.received
    finally:
        engine.close()


def test_an_instance_in_a_store_of_its_own_keys_enrols_as_one_in_a_file_does(engine, tmp_path):
    keys = KeyFile(tmp_path / "instance.json")
    instance = Instance(engine.url, keys=keys, enrollment_token=engine.token())
    assert instance.identity["instanceFp"] == instance.fingerprint
    with pytest.raises(TypeError):
        Instance(engine.url)


class Answering:
    """What sends for an agent (an EngineConnection), answering every request with one answer: an engine that
    answers what the protocol doesn't."""

    fingerprint, identity, last_identity = "ed25519:" + "00" * 32, {}, None

    def __init__(self, answer: dict):
        self.answer = answer

    def request(self, method, path, body=None, patient: bool | float = False):
        return 200, self.answer

    def read(self, path):
        return 200, self.answer

    def proof_headers(self, method, path, data):
        return {}


def test_an_address_that_isn_t_a_service_s_is_refused(tmp_path):
    """Catches an address with a space in it, or not a string, taken; and a transport made for what isn't http(s)."""
    for wrong in ("https://policy.example.com /x", None):
        with pytest.raises(ValueError, match="an http\\(s\\) URL with a host and nothing else"):
            Instance(wrong, key_file=tmp_path / "instance.json")  # pyright: ignore[reportArgumentType]
    with pytest.raises(ValueError, match="http or https"):
        http_sender("ftp://policy.example.com", 1.0)


def test_enrolling_without_a_token_or_with_what_isn_t_one_or_at_a_busy_engine(engine, tmp_path):
    """No token: an error saying one is needed. What isn't a token: never sent. A busy engine: unavailable, not an
    error to fix."""
    with pytest.raises(IntegrationError, match="was given no enrollment token"):
        Instance(engine.url, key_file=tmp_path / "none.json").identity  # noqa: B018
    wrong = Instance(engine.url, key_file=tmp_path / "wrong.json", enrollment_token="linkhash-enrol.research.agent")
    with pytest.raises(IntegrationError, match="that isn't an enrollment token"):
        wrong.identity  # noqa: B018
    engine.busy = True
    with pytest.raises(EngineUnavailable, match="^POST /v1/instances/challenge: too many requests"):
        instance_at(engine, tmp_path, "busy.json").identity  # noqa: B018


def test_an_ask_answer_without_a_state_is_an_error():
    with pytest.raises(IntegrationError, match="HTTP 200"):
        asked(Answering({"askId": "ask_1"}), "ask_1")


def test_published_keys_that_can_t_be_read_are_refused():
    with pytest.raises(PolicyServiceError, match="can't be read"):
        Engine(
            Answering({"keys": [{"kid": "ed25519:00", "use": "decisions", "status": "active", "x": "!"}]})
        ).decision_keys()


@pytest.mark.parametrize(
    "host, warned",
    [
        ("policy.example.com", True),
        ("10.0.0.7", True),
        ("0.0.0.0", True),
        ("localhost", False),
        ("localhost.", False),
        ("agent.localhost", False),
        ("127.0.0.1", False),
        ("[::1]", False),
    ],
)
def test_plain_http_off_this_machine_is_warned_about_for_the_engine_and_the_vault(tmp_path, caplog, host, warned):
    """An engine's or a vault's address over plain HTTP to a host that isn't this machine is taken, with a warning
    that names its scheme, host and port (never its path) and what crosses the network unencrypted. None for this
    machine's own address, and none for https. Catches the warning lost for a client made without a domain's
    library, or given for localhost."""
    with caplog.at_level(logging.WARNING, logger="linkhash.core"):
        instance = Instance(f"http://{host}:8080/served-under", key_file=tmp_path / "a.json")
        RemoteVault(f"http://{host}:8081/served-under", instance=instance)
        RemoteVault(f"https://{host}", instance=Instance(f"https://{host}", key_file=tmp_path / "b.json"))
    said = [r.getMessage() for r in caplog.records if r.name == "linkhash.core" and r.levelno == logging.WARNING]
    if not warned:
        assert said == []
        return
    assert len(said) == 2 and not any("served-under" in s for s in said)
    assert said[0].startswith(f"http://{host}:8080 is plain HTTP (the policy engine's address): the instance's")
    assert said[1].startswith(f"http://{host}:8081 is plain HTTP (the vault's address): the decision tokens")
    assert all("cross the network unencrypted" in s for s in said)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="linkhash.core"):  # the same addresses again: said once is enough
        RemoteVault(f"http://{host}:8081/served-under", instance=instance)
    assert [r for r in caplog.records if r.name == "linkhash.core"] == []
