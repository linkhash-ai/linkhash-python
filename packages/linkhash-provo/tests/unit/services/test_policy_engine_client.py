"""The policy engine's client (linkhash.provo.services), against a stand-in engine served on this
machine: an instance enrols once with a token and a key it made, renews with the key alone, replaces its key before
its certificate lapses, numbers and signs each request; the engine's verdict comes back signed and checked; and
what the engine can't answer is told apart from a setup that is wrong."""

import json
import os
import socket
import stat
import threading
import time
from collections.abc import Callable

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from linkhash.core.decision_tokens import read
from linkhash.core.services import Instance, KeyFile
from linkhash.core.services.protocol import http_sender, public_hex
from support.policy_engine_stand_in import WALLET, PolicyEngine

from linkhash.provo import DecisionRequest, EngineUnavailable, IntegrationError, LocalSigner, PolicyServiceError, Rail
from linkhash.provo.services import RemoteEngine, Verdict
from linkhash.provo.spec.tokens import intent_hash

SIGNER = LocalSigner(bytes(range(32)))
ME = "/v1/instances/me"
CERTIFICATE_SECONDS, PAST_HALF = 60, 31  # past half of it, and within the clock difference the stand-in allows
ENROL, CHALLENGE, RENEW, ROTATE = (
    ("POST", "/v1/enrol"),
    ("POST", "/v1/instances/challenge"),
    ("POST", "/v1/instances/token"),
    ("POST", "/v1/instances/rotate"),
)


class MovedClock:
    """An instance's clock: the machine's, moved on by what a test lets pass. A certificate gets old without a wait
    on a real one so short that a slow machine lets it lapse."""

    def __init__(self):
        self.ahead = 0

    def __call__(self) -> float:
        return time.time() + self.ahead


@pytest.fixture
def engine():
    e = PolicyEngine(receipt_key=SIGNER)
    yield e
    e.close()


def asked_about(amount="0.25", key="k1", quote=False, rail=Rail.X402) -> DecisionRequest:
    """One payment as a policy puts it to its engine: its intent and offer as the receipt will carry them."""
    intent = {"to": "api.example.com", "maxMoney": {"amount": amount, "currency": "USDC"}}
    offer = {"payTo": "0x00000000000000000000000000000000000000bb", "amount": amount, "asset": "USDC"}
    return DecisionRequest(
        policy_id="named-by-nobody",
        rail=rail,
        agent="briefing-agent",
        idempotency_key=key,
        intent=intent,
        offer=offer,
        spent={},
        spent_today={},
        held={},
        quote=quote,
    )


# ---- an instance: its key, its enrolment, its requests -----------------------------------------------------


def test_an_instance_enrols_once_and_then_needs_only_its_key(engine, tmp_path):
    """The token is read when the instance has to enrol, and never again: a second instance on the same key file,
    given no token, is known by its key. Catches a token read (or sent) when there was no need for it."""
    read_token = []

    def token():
        read_token.append(1)
        return issued

    issued = engine.token()
    first = Instance(engine.url, key_file=tmp_path / "instance.json", enrollment_token=token)
    assert first.last_identity is None and read_token == []  # nothing is asked, or read, until it's used
    status, me = first.request("GET", ME)
    assert (status, me) == (
        200,
        {
            "instanceFp": first.fingerprint,
            "agent": "briefing-agent",
            "group": "research",
            "org": "acme",
            "policyId": "acme/research",
        },
    )
    assert first.identity["policyId"] == "acme/research" and engine.instances() == [first.fingerprint]
    again = Instance(engine.url, key_file=tmp_path / "instance.json")
    assert again.request("GET", ME)[0] == 200 and again.fingerprint == first.fingerprint
    assert len(read_token) == 1 and engine.received.count(ENROL) == 1


def test_the_key_file_holds_one_key_for_its_owner_alone(tmp_path):
    """The key is made on first use, kept, and readable by nobody else. Catches a key made afresh each time (the
    engine would know none of them) or a file others on the machine can read."""
    path = tmp_path / "keys" / "instance.json"  # its folder is made too
    keys = KeyFile(path)
    first = public_hex(keys.key())
    assert public_hex(KeyFile(path).key()) == first and len(first) == 64
    if os.name == "posix":  # Windows has no owner-only mode bits; its ACLs are the user profile's
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert set(json.loads(path.read_text())) == {"seed"}


def test_an_instance_replaces_its_key_before_its_certificate_lapses(tmp_path):
    """A certificate with under half of it left (or a day, for a long one) is replaced on the next use: a new key,
    signed with both, and the old one is no instance any more. Catches an instance that runs until the engine stops
    knowing it."""
    engine = PolicyEngine(certificate_seconds=CERTIFICATE_SECONDS)
    try:
        clock = MovedClock()
        instance = Instance(
            engine.url, key_file=tmp_path / "instance.json", enrollment_token=engine.token(), clock=clock
        )
        enrolled_as = instance.fingerprint
        assert instance.request("GET", ME)[0] == 200 and instance.fingerprint == enrolled_as
        clock.ahead = PAST_HALF
        assert instance.request("GET", ME)[0] == 200
        assert instance.fingerprint != enrolled_as and engine.instances() == [instance.fingerprint]
        assert ROTATE in engine.received
        assert set(json.loads((tmp_path / "instance.json").read_text())) == {"seed"}  # the new key is the key
    finally:
        engine.close()


def test_a_rotation_whose_answer_was_lost_is_finished_at_once_and_by_the_next_start(tmp_path):
    """The engine made the rotation and the answer never arrived: the new key was kept in the file before the
    engine was asked, so the instance finds itself enrolled under it at once, and a start would too. Catches an
    instance locked out by a lost reply, with only a restart or a new enrolment token to save it."""
    engine = PolicyEngine(certificate_seconds=CERTIFICATE_SECONDS)
    real, lost = http_sender(engine.url, 5), []

    def losing(method, path, body, headers):
        answer = real(method, path, body, headers)
        if path == "/v1/instances/rotate" and not lost:
            lost.append(path)
            raise EngineUnavailable("the answer was lost on the way back")
        return answer

    try:
        key_file = tmp_path / "instance.json"
        clock = MovedClock()
        first = Instance(engine.url, key_file=key_file, enrollment_token=engine.token(), send=losing, clock=clock)
        assert first.request("GET", ME)[0] == 200
        clock.ahead = PAST_HALF  # under half of its certificate left: replaced, and the answer lost
        assert first.request("GET", ME)[0] == 200 and lost == ["/v1/instances/rotate"]
        assert set(json.loads(key_file.read_text())) == {"seed"}  # the rotation is finished here, at once
        restarted = Instance(engine.url, key_file=key_file)  # no token: it has one use, and it's used
        assert restarted.request("GET", ME)[0] == 200
        assert engine.instances() == [restarted.fingerprint] and engine.received.count(ENROL) == 1
    finally:
        engine.close()


class KeysHeldElsewhere:
    """A store of one's own, as Instance(keys=…) takes one (a KMS's, say): its keys made and kept here, never in a
    file."""

    def __init__(self, name: str):
        self.name, self.held = name, {}

    def key(self):
        return self.held.setdefault("current", Ed25519PrivateKey.generate())

    def next_key(self):
        return self.held.setdefault("next", Ed25519PrivateKey.generate())

    def has_next(self) -> bool:
        return "next" in self.held

    def promote(self) -> None:
        self.held["current"] = self.held.pop("next")


def test_an_instance_s_keys_can_be_held_by_a_store_of_its_own_and_rotate_there(tmp_path):
    """Instance(keys=…): the store makes the key, keeps the next one through a rotation, and promotes it; the
    instance writes no file. Catches an instance that can only keep its key in a file, so a server's instance keys
    can't be held by its KMS."""
    engine = PolicyEngine(certificate_seconds=CERTIFICATE_SECONDS)
    try:
        store = KeysHeldElsewhere("kms:instance-briefing-agent")
        clock = MovedClock()
        instance = Instance(engine.url, keys=store, enrollment_token=engine.token(), clock=clock)
        enrolled_as = instance.fingerprint
        assert instance.request("GET", ME)[0] == 200
        clock.ahead = PAST_HALF
        assert instance.request("GET", ME)[0] == 200
        assert instance.fingerprint != enrolled_as and engine.instances() == [instance.fingerprint]
        assert ROTATE in engine.received and not store.has_next() and not list(tmp_path.iterdir())
    finally:
        engine.close()


def test_requests_on_one_store_are_numbered_upward_whichever_object_sends_them(engine):
    """Two Instance objects on one store count as one holder of the key, as two on one key file do."""
    store = KeysHeldElsewhere("kms:instance-briefing-agent")
    one = Instance(engine.url, keys=store, enrollment_token=engine.token())
    one.request("GET", ME)
    two = Instance(engine.url, keys=store)
    for instance in (two, one, two, one):
        instance.request("GET", ME)
    heard = engine.counters[one.fingerprint]
    assert len(heard) == 5 and heard == sorted(set(heard))


class SharedKeys(KeysHeldElsewhere):
    """A store that processes share (a cluster's database, say), seen by one of them: the key, the count its requests
    are numbered from, and the hold while one of them enrols or replaces the key are all in what they share."""

    def __init__(self, shared: dict):
        super().__init__("db:instance-briefing-agent")
        self.held = shared["keys"]
        self._shared = shared

    def next_number(self) -> int:
        with self._shared["counting"]:
            self._shared["number"] += 1
            return self._shared["number"]

    def holding(self):
        return self._shared["hold"]


def shared_store() -> dict:
    return {"keys": {}, "number": 1000, "counting": threading.Lock(), "hold": threading.RLock()}


def test_processes_that_share_a_store_number_their_requests_from_its_one_count(engine):
    """Two processes holding one instance's key (two copies of a service) number its requests from the store's count,
    Catches each process counting from its own start, which the protocol
    forbids."""
    shared = shared_store()
    one = Instance(engine.url, keys=SharedKeys(shared), enrollment_token=engine.token())
    two = Instance(engine.url, keys=SharedKeys(shared))
    for instance in (one, two, one, two, two):
        instance.request("GET", ME)
    assert engine.counters[one.fingerprint] == [1001, 1002, 1003, 1004, 1005]


def test_processes_that_share_a_store_enrol_once_however_many_start_at_once(engine):
    """Started at once, one of them enrols with the token (it has one use) while the others wait, then renew with
    the key it enrolled. Catches each process enrolling for itself, all but the first refused."""
    shared, answers = shared_store(), []
    token = engine.token()
    instances = [Instance(engine.url, keys=SharedKeys(shared), enrollment_token=token) for _ in range(3)]
    threads = [threading.Thread(target=lambda i=i: answers.append(i.request("GET", ME)[0])) for i in instances]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert answers == [200, 200, 200] and engine.received.count(ENROL) == 1


def test_when_one_process_replaces_the_shared_key_another_renews_with_the_new_one(engine):
    """One process rotates the key the store holds; another, still holding a JWT for the old key, is turned away as
    not enrolled the next time and renews with the key the store now has. Catches a process locked out until it
    restarts, because another replaced the key under it."""
    shared = shared_store()
    one = Instance(engine.url, keys=SharedKeys(shared), enrollment_token=engine.token())
    two = Instance(engine.url, keys=SharedKeys(shared))
    one.request("GET", ME)
    two.request("GET", ME)
    before = one.fingerprint
    one.rotate()
    assert one.fingerprint == two.fingerprint != before and engine.instances() == [one.fingerprint]
    assert two.request("GET", ME)[0] == 200
    identity = two.last_identity
    assert identity is not None and identity["instanceFp"] == one.fingerprint
    assert engine.received.count(ROTATE) == 1 and engine.received.count(ENROL) == 1


def test_an_instance_keeps_its_key_in_a_file_or_a_store_never_both(tmp_path):
    with pytest.raises(TypeError, match="give one"):
        Instance("http://engine.test", key_file=tmp_path / "instance.json", keys=KeysHeldElsewhere("elsewhere"))
    with pytest.raises(TypeError, match="give one"):
        Instance("http://engine.test")


def test_a_jwt_that_names_a_policy_the_group_no_longer_has_is_renewed(engine, tmp_path):
    """The engine turns the request away as stale, the instance gets a fresh JWT and asks once more: the caller
    sees only the answer. Catches a policy change at the engine that fails every payment until a restart."""
    instance = Instance(engine.url, key_file=tmp_path / "instance.json", enrollment_token=engine.token())
    assert instance.request("GET", ME)[0] == 200
    engine.move_to("operations")
    before = len(engine.received)
    status, me = instance.request("GET", ME)
    assert status == 200 and me is not None and me["group"] == "operations"
    assert engine.received[before:] == [("GET", ME), CHALLENGE, RENEW, ("GET", ME)]
    assert instance.identity["policyId"] == "acme/operations"


def test_requests_on_one_key_are_numbered_upward_whichever_object_sends_them(engine, tmp_path):
    """Two Instance objects on one key file, in one process, count as one: each request's number is higher than
    the last. Catches a count kept per object, which the protocol forbids."""
    one = Instance(engine.url, key_file=tmp_path / "instance.json", enrollment_token=engine.token())
    one.request("GET", ME)
    two = Instance(engine.url, key_file=tmp_path / "instance.json")
    for instance in (two, one, two, one):
        instance.request("GET", ME)
    heard = engine.counters[one.fingerprint]
    assert len(heard) == 5 and heard == sorted(set(heard))


def test_a_copy_of_the_key_file_counts_apart_so_the_engine_can_notice_it(engine, tmp_path):
    """A key file copied elsewhere counts from its own start: the holder of the first file then sends a number
    under the copy's, which is what an engine looks for. Catches one count for every key in the process, which
    would hide a copied key from the engine whenever both holders ran in one place."""
    real = Instance(engine.url, key_file=tmp_path / "instance.json", enrollment_token=engine.token())
    real.request("GET", ME)
    (tmp_path / "copy.json").write_text((tmp_path / "instance.json").read_text())
    copy = Instance(engine.url, key_file=tmp_path / "copy.json")
    assert (
        copy.request("GET", ME)[0] == 200 and copy.fingerprint == real.fingerprint
    )  # the engine can't tell them apart
    real.request("GET", ME)
    first, copied, again = engine.counters[real.fingerprint]
    assert first < again < copied


def test_many_threads_use_one_instance_and_it_enrols_once(engine, tmp_path):
    """Eight requests at once on an instance that isn't enrolled yet: one of them enrols, the others wait for it.
    Catches each thread enrolling for itself (the engine refuses the same key twice)."""
    instance = Instance(engine.url, key_file=tmp_path / "instance.json", enrollment_token=engine.token())
    go, answers = threading.Barrier(8), []

    def ask():
        go.wait(5)
        try:
            answers.append(instance.request("GET", ME)[0])
        except Exception as e:  # kept, so the assertion below shows what a thread raised
            answers.append(e)

    threads = [threading.Thread(target=ask) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert answers == [200] * 8 and engine.received.count(ENROL) == 1


def test_an_engine_that_can_t_answer_isn_t_a_setup_that_is_wrong(engine, tmp_path):
    """Down, busy, hanging up or not there at all: EngineUnavailable, to ask again. A key the engine no longer
    knows, or a token it never issued: IntegrationError with the engine's own code, to fix. Catches the two being
    mixed up, which sends an operator after a fault that isn't theirs, or retries one that never mends."""
    instance = Instance(engine.url, key_file=tmp_path / "instance.json", enrollment_token=engine.token())
    assert instance.request("GET", ME)[0] == 200
    for switch in ("down", "busy", "drops"):
        setattr(engine, switch, True)
        with pytest.raises(EngineUnavailable):
            instance.request("GET", ME)
        setattr(engine, switch, False)
    assert instance.request("GET", ME)[0] == 200  # back: nothing about the instance had to change
    engine.revoke(instance.fingerprint)
    with pytest.raises(IntegrationError, match="isn't enrolled") as revoked:
        instance.request("GET", ME)
    assert revoked.value.code == "not_enrolled"

    stranger = Instance(
        engine.url, key_file=tmp_path / "other.json", enrollment_token="linkhash-enrol.research.briefing-agent.ffff"
    )
    with pytest.raises(IntegrationError, match="enrolment token isn't valid") as unknown:
        stranger.request("GET", ME)
    assert unknown.value.code == "not_enrolled"

    with socket.socket() as taken:  # a port nothing listens on
        taken.bind(("127.0.0.1", 0))
        nowhere = f"http://127.0.0.1:{taken.getsockname()[1]}"
    with pytest.raises(EngineUnavailable):
        Instance(nowhere, key_file=tmp_path / "nowhere.json", enrollment_token=engine.token()).request("GET", ME)


def test_a_token_whose_secret_has_dots_in_it_enrols_as_any_other(engine, tmp_path):
    """The secret is the engine's, read as it is."""
    token = engine.token(secret="part.of.its.secret")
    assert len(token.split(".")) == 7
    instance = Instance(engine.url, key_file=tmp_path / "instance.json", enrollment_token=token)
    assert instance.identity["agent"] == engine.agent and instance.identity["group"] == engine.group


def test_what_isn_t_an_enrolment_token_is_never_sent(engine, tmp_path):
    """Catches a secret of some other kind, given by mistake, being posted to the engine."""
    wrongs = (
        "sk_test_not_a_token",
        "linkhash-enrol.research.briefing-agent",
        "linkhash-enrol..briefing-agent.secret",
        "linkhash-enrol.research..secret",
        "linkhash-enrol.research.briefing-agent.",
    )
    for wrong in wrongs:
        instance = Instance(engine.url, key_file=tmp_path / "instance.json", enrollment_token=wrong)
        with pytest.raises(IntegrationError, match="that isn't an enrollment token"):
            instance.request("GET", ME)
    with pytest.raises(IntegrationError, match="was given no enrollment token") as none:
        Instance(engine.url, key_file=tmp_path / "instance.json").request("GET", ME)
    assert none.value.code == "not_enrolled" and ENROL not in engine.received


# ---- the engine's verdict on a payment --------------------------------------------------------------------


def remote(engine, tmp_path, instrument: str | dict | Callable = "research-wallet") -> RemoteEngine:
    instance = Instance(engine.url, key_file=tmp_path / "instance.json", enrollment_token=engine.token())
    return RemoteEngine(instance, instrument=instrument)


def test_an_approval_comes_back_signed_by_the_engine_for_this_payment(engine, tmp_path):
    """The payment is sent as the receipt will carry it, with the instrument that pays, and the answer is the
    engine's own: its decision id, its policy and version, and its token for this intent and offer. Catches a
    verdict taken on trust, or recorded under a name the caller made up."""
    asking = remote(engine, tmp_path)
    assert asking.known_policy_id is None  # not asked yet
    request = asked_about()
    verdict = asking.decide(request)
    assert isinstance(verdict, Verdict) and (verdict.kind, verdict.policy_mode) == ("allow", "enforce")
    assert (verdict.policy_id, verdict.policy_version) == ("acme/research", 3) == (asking.known_policy_id, 3)
    assert verdict.token == verdict.signed and verdict.approval is None
    _, claims, _, _ = read(verdict.token)
    assert claims["decisionId"] == verdict.decision_id and claims["instanceFp"] == asking.instance.fingerprint
    hashed = intent_hash(request.intent, request.offer)
    assert claims["intentHash"] == claims["actionHash"] == hashed and claims["domain"] == "payments"
    (sent,) = engine.evaluated
    assert sent == {  # the payment as the payments domain's action, done with the instrument; no domain named
        "idempotencyKey": "k1",
        "capability": "research-wallet",
        "dryRun": False,
        "action": {"rail": "x402", "intent": request.intent, "offer": request.offer},
    }
    assert engine.approved == [(verdict.decision_id, "0.25", "USDC")]


def test_a_refusal_and_an_ask_are_signed_too_and_a_quote_counts_nothing(engine, tmp_path):
    """A refusal carries the engine's reasons and its signed token, as an ask does, to keep on the receipt; an ask
    says who is asked; a quote is decided, and neither counted nor given a token to pay with.
    Catches a quote that uses up room, and an ask the agent can't follow up."""
    engine.limit, engine.ask_over = "5", "1"
    asking = remote(engine, tmp_path)
    refused = asking.decide(asked_about("9.00", "k1"))
    assert isinstance(refused, Verdict)
    assert (refused.kind, refused.reasons, refused.token) == ("deny", ("per_payment_cap",), refused.signed)
    assert read(refused.token)[1]["kind"] == "deny"
    held = asking.decide(asked_about("2.00", "k2"))
    assert isinstance(held, Verdict) and held.kind == "ask" and read(held.token)[1]["kind"] == "ask"
    assert held.approval is not None and held.approval["approvers"] == ["finance"]
    assert asking.asked(held)["state"] == "waiting" == asking.asked(held.approval["askId"])["state"]
    quoted = asking.decide(asked_about("0.50", "k3", quote=True))
    assert (quoted.kind, quoted.token) == ("allow", None) and engine.approved == []
    with pytest.raises(IntegrationError, match="no ask of this agent's") as unknown:
        asking.asked("dec_never_made")
    assert unknown.value.code == "no_such_ask"


def test_what_pays_is_named_as_an_id_a_wallet_or_by_a_function_of_the_payment(engine, tmp_path):
    """Catches the instrument being dropped from the request (the engine checks its caps and whose it is), and an
    instrument the group may not use being read as a refusal by policy."""
    seen = []

    def chosen(request):
        seen.append(request.rail)
        return dict(WALLET)

    asking = remote(engine, tmp_path, instrument=chosen)
    assert asking.decide(asked_about()).kind == "allow"
    assert seen == ["x402"] and engine.evaluated[0]["capability"] == WALLET
    someone_elses = RemoteEngine(asking.instance, instrument="treasury-wallet")
    with pytest.raises(IntegrationError, match="may not use") as refused:
        someone_elses.decide(asked_about(key="k2"))
    assert refused.value.code == "instrument_not_allowed"


def test_a_verdict_the_engine_s_published_key_didn_t_sign_is_no_verdict(engine, tmp_path):
    """Catches an answer from something between the agent and the engine being taken for the engine's."""
    asking = remote(engine, tmp_path)
    engine.forged = True
    with pytest.raises(PolicyServiceError, match="isn't signed by the engine's key"):
        asking.decide(asked_about())


@pytest.mark.parametrize(
    "unsigned", [{"reasons": 5}, {"reasons": [1, 2]}, {"reasons": "over_limit"}, {"approval": ["ask_1"]}]
)
def test_what_an_answer_says_beside_its_token_of_the_wrong_kind_is_no_verdict(engine, tmp_path, unsigned):
    """What the token doesn't sign (its reasons, an ask's approval) of a kind the protocol never gives. Catches a
    TypeError out of the payment in place of the engine's answer refused."""
    real = http_sender(engine.url, 5)

    def rewriting(method, path, body, headers):
        status, answer = real(method, path, body, headers)
        return status, ({**answer, **unsigned} if path == "/v1/evaluate" and isinstance(answer, dict) else answer)

    instance = Instance(
        engine.url, key_file=tmp_path / "instance.json", enrollment_token=engine.token(), send=rewriting
    )
    with pytest.raises(PolicyServiceError, match="the engine's verdict gives its"):
        RemoteEngine(instance, instrument="research-wallet").decide(asked_about())


def test_what_an_answer_says_beside_its_token_is_what_the_token_says(engine, tmp_path):
    """The policy's name is written on the receipt from the answer, which nothing signs: it is taken only when the
    engine's token names the same policy. Catches a decision recorded under a policy the engine never decided it
    under, to be found out only when someone verifies the receipt."""
    asking = remote(engine, tmp_path)
    engine.relabelled = "acme/treasury"
    with pytest.raises(PolicyServiceError, match="the decision token's policyId isn't this action's"):
        asking.decide(asked_about())


@pytest.mark.parametrize(
    ("claim", "said"),
    [
        ("kind", {"kind": "allow"}),
        ("policyMode", {"policyMode": "observe"}),
        ("policyVer", {"policyVersion": "another"}),
    ],
)
def test_a_refusal_relabelled_on_the_way_is_no_verdict(engine, tmp_path, claim, said):
    """The engine refused the payment, and what is between it and the agent changed what the answer says beside its
    token. Catches an "allow" taken for a payment the engine denied, or a refusal taken for one that only watches."""
    real = http_sender(engine.url, 5)

    def rewriting(method, path, body, headers):
        status, answer = real(method, path, body, headers)
        return status, ({**answer, **said} if path == "/v1/evaluate" and isinstance(answer, dict) else answer)

    engine.refuse = "per_payment_cap"
    instance = Instance(
        engine.url, key_file=tmp_path / "instance.json", enrollment_token=engine.token(), send=rewriting
    )
    with pytest.raises(PolicyServiceError, match=f"the decision token's {claim} isn't this action's"):
        RemoteEngine(instance, instrument="research-wallet").decide(asked_about())


def test_a_verdict_whose_token_names_another_payment_is_no_verdict(engine, tmp_path):
    """The engine signs the payment's own hash as intentHash, which a receipt is checked by. Catches an allow of one
    payment written on the receipt of another."""
    engine.names_payment = "sha256:" + "0" * 64
    with pytest.raises(PolicyServiceError, match="the decision token's intentHash isn't this payment's"):
        remote(engine, tmp_path).decide(asked_about())
