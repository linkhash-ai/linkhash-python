"""What a vault answers is checked before the client keeps it: a countersignature must be signed with the vault's
identity key, of the type asked for, over this decision (and, settled, this receipt), and name this vault; anything
else is no countersignature. A policy's proof the engine refuses to give is a refusal, not an engine out of reach. A
vault's address carries nothing but where it is. Each against the stand-in vault and engine, the vault made to answer
wrongly in one way at a time."""

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from service_stand_ins.engine import EngineStandIn
from service_stand_ins.vault import VaultStandIn

from linkhash.core import canonicalize, sha256_hex_prefixed
from linkhash.core.errors import EngineUnavailable, PolicyServiceError
from linkhash.core.services import Instance
from linkhash.core.services.protocol import Engine, NotCountersigned, RemoteVault, http_sender

ACTION = {"tool": "search", "query": "weather"}
RECEIPT = {"receiptHash": "sha256:" + "ab" * 32, "amountSettled": {"amount": "0.05", "currency": "USDC"}}


def resigned(statement: dict, key: Ed25519PrivateKey) -> dict:
    hashed = sha256_hex_prefixed(canonicalize(statement))
    return {"statement": statement, "signature": "ed25519:" + key.sign(hashed.encode()).hex()}


# How a vault's countersignature can be wrong: (what it is called, what it does to one the vault made)
WRONG = [
    ("anything at all", lambda vault, made: {"type": "anything"}),
    ("signed with another key", lambda vault, made: resigned(made["statement"], Ed25519PrivateKey.generate())),
    ("unsigned", lambda vault, made: {"statement": made["statement"], "signature": "ed25519:00"}),
    (
        "over another decision",
        lambda vault, made: resigned({**made["statement"], "decisionId": "dec_other"}, vault.identity),
    ),
    (
        "over another action",
        lambda vault, made: resigned({**made["statement"], "actionHash": "sha256:" + "00" * 32}, vault.identity),
    ),
    (
        "of the other type",
        lambda vault, made: resigned(
            {
                **made["statement"],
                "type": "vault.settled" if made["statement"]["type"] == "vault.approved" else "vault.approved",
            },
            vault.identity,
        ),
    ),
    ("naming another vault", lambda vault, made: resigned({**made["statement"], "by": "vault-other"}, vault.identity)),
    (
        "over another receipt",
        lambda vault, made: resigned({**made["statement"], "receiptHash": "sha256:" + "cd" * 32}, vault.identity),
    ),
]


WRONG_APPROVED = [(name, wrong) for name, wrong in WRONG if name != "over another receipt"]  # over no receipt


def wrongly(vault: VaultStandIn, wrong):
    """The vault reached through a network that makes each countersignature it answers wrong in one way."""
    real = http_sender(vault.url, 5.0)

    def send(method, path, body, headers):
        status, answer = real(method, path, body, headers)
        if isinstance(answer, dict) and isinstance(answer.get("countersignature"), dict):
            answer = {**answer, "countersignature": wrong(vault, answer["countersignature"])}
        return status, answer

    return send


@pytest.fixture
def engine():
    served = EngineStandIn()
    yield served
    served.close()


def approval(engine: EngineStandIn, tmp_path) -> tuple[Instance, str, dict]:
    instance = Instance(engine.url, key_file=tmp_path / "instance.json", enrollment_token=engine.token())
    hashed = sha256_hex_prefixed(canonicalize(ACTION))
    answer, claims = Engine(instance).evaluate(
        capability="research-tool", action=ACTION, action_hash=hashed, idempotency_key="k1"
    )
    return instance, answer["token"], claims


@pytest.mark.parametrize("name,wrong", WRONG_APPROVED, ids=[name for name, _ in WRONG_APPROVED])
def test_a_countersignature_that_isn_t_the_vault_s_over_this_payment_is_none(engine, tmp_path, name, wrong):
    """Catches whatever object a vault answers with kept as its countersignature, and the payment sent on it."""
    vault = VaultStandIn()
    try:
        instance, token, claims = approval(engine, tmp_path)
        remote = RemoteVault(vault.url, instance=instance, send=wrongly(vault, wrong))
        with pytest.raises(PolicyServiceError, match="isn't its countersignature"):
            remote.authorize({"kind": "test", "token": token, "payload": {"to": "x"}}, claims)
        signature = vault.sign_for({"payload": {"to": "x"}})[0]["signature"]
        with pytest.raises(NotCountersigned, match="isn't its countersignature"):
            remote.check({"kind": "test", "token": token, "payload": {"to": "x"}, "signature": signature}, claims)
    finally:
        vault.close()


def test_an_authorization_whose_countersignature_is_null_is_none(engine, tmp_path):
    """Catches a null in the countersignature's place read as an answer that needs none, and the payment made on it."""
    vault = VaultStandIn()
    real = http_sender(vault.url, 5.0)

    def nulled(method, path, body, headers):
        status, answer = real(method, path, body, headers)
        return status, {**answer, "countersignature": None} if path == "/v1/authorize" and status == 200 else answer

    try:
        instance, token, claims = approval(engine, tmp_path)
        with pytest.raises(PolicyServiceError, match="isn't its countersignature"):
            RemoteVault(vault.url, instance=instance, send=nulled).authorize(
                {"kind": "test", "token": token, "payload": {"to": "x"}}, claims
            )
    finally:
        vault.close()


@pytest.mark.parametrize("name,wrong", WRONG, ids=[name for name, _ in WRONG])
def test_a_settled_countersignature_that_isn_t_the_vault_s_over_this_receipt_is_none(engine, tmp_path, name, wrong):
    vault = VaultStandIn()
    try:
        instance, token, claims = approval(engine, tmp_path)
        remote = RemoteVault(vault.url, instance=instance, send=wrongly(vault, wrong))
        with pytest.raises(NotCountersigned, match="isn't its settled countersignature"):
            remote.countersign({"kind": "test", "token": token, "receipt": RECEIPT}, claims)
    finally:
        vault.close()


def test_a_vault_that_replaced_its_key_is_asked_who_it_is_again(engine, tmp_path):
    vault = VaultStandIn()
    try:
        instance, token, claims = approval(engine, tmp_path)
        remote = RemoteVault(vault.url, instance=instance)
        first = remote.identity()["key"]
        vault.identity = Ed25519PrivateKey.generate()  # replaced since it was first asked
        settled = remote.countersign({"kind": "test", "token": token, "receipt": RECEIPT}, claims)
        assert settled["statement"]["type"] == "vault.settled" and remote.identity()["key"] == vault.public_key != first
    finally:
        vault.close()


def test_a_vault_that_says_who_it_is_without_a_key_says_nothing(engine, tmp_path):
    instance, _, _ = approval(engine, tmp_path)
    for said in ({"vaultId": "vault-1"}, {"key": "00" * 32}, {"vaultId": 7, "key": "00" * 32}, ["vault-1"]):
        remote = RemoteVault("https://vault.example", instance=instance, send=lambda *a, said=said: (200, said))
        with pytest.raises(EngineUnavailable, match="who it is"):
            remote.identity()


class Proofless:
    """What sends for the agent, before an engine that answers each policy's proof with one status."""

    fingerprint, identity, last_identity = "ed25519:" + "00" * 32, {}, {}

    def __init__(self, status: int):
        self.status, self.read_paths = status, []

    def proof_headers(self, method, path, data):
        return {"X-Linkhash-Instance-Key": "00" * 32}

    def read(self, path):
        self.read_paths.append(path)
        return self.status, {"error": "no such published policy"}

    def request(self, *args, **kwargs):
        raise AssertionError("the vault's client asks the engine for nothing signed")


def proof_asked(status: int, claims: dict) -> tuple[PolicyServiceError, list]:
    """What the client raises when the vault asks for the policy's proof and the engine answers status."""
    sender = Proofless(status)

    def vault(method, path, body, headers):
        if path == "/v1/identity":
            return 200, {"vaultId": "vault-1", "key": "11" * 32}
        return 409, {"error": "send the policy's proof", "code": "policy_proof_needed"}

    with pytest.raises(PolicyServiceError) as raised:  # EngineUnavailable is one too
        RemoteVault("https://vault.example", instance=sender, send=vault).check({"kind": "test"}, claims)
    return raised.value, sender.read_paths


@pytest.mark.parametrize("status", [400, 403, 404, 409])
def test_a_proof_the_engine_answers_it_won_t_give_is_a_refusal_not_an_engine_out_of_reach(status):
    """Catches a policy the engine never published read as "the engine can't be reached", which an agent that pays
    while the vault is out of reach then pays under."""
    raised, _ = proof_asked(status, {"decisionId": "d", "group": "research", "policyVer": 3})
    assert isinstance(raised, PolicyServiceError) and not isinstance(raised, EngineUnavailable)


@pytest.mark.parametrize("status", [429, 500, 503])
def test_a_proof_the_engine_can_t_give_now_is_an_engine_out_of_reach(status):
    raised, _ = proof_asked(status, {"decisionId": "d", "group": "research", "policyVer": 3})
    assert isinstance(raised, EngineUnavailable)


def test_the_policy_s_group_and_version_are_quoted_in_the_proof_s_path():
    _, paths = proof_asked(503, {"decisionId": "d", "group": "../../v1/evaluate?x=", "policyVer": "3/../4"})
    assert paths == ["/v1/policies/..%2F..%2Fv1%2Fevaluate%3Fx%3D/3%2F..%2F4/proof"]
    raised, paths = proof_asked(503, {"decisionId": "d", "group": ["research"], "policyVer": 3})
    assert isinstance(raised, PolicyServiceError) and not isinstance(raised, EngineUnavailable) and paths == []


@pytest.mark.parametrize(
    "address",
    [
        "https://agent:S3CRET@vault.example",  # pragma: allowlist secret
        "http://agent:S3CRET@vault.internal:8080",  # pragma: allowlist secret
        "https://vault.example?token=S3CRET",
        "https://vault.example#S3CRET",
        "vault.example",
    ],
)
def test_a_vault_address_with_more_than_where_the_vault_is_is_refused_without_repeating_it(address):
    with pytest.raises(ValueError) as refused:
        RemoteVault(address, instance=Proofless(200))
    assert "S3CRET" not in str(refused.value)


def test_a_vault_shows_where_it_is_and_nothing_more():
    remote = RemoteVault("https://vault.example:8443/a/path/", instance=Proofless(200))
    assert (
        remote.url == "https://vault.example:8443/a/path"
        and repr(remote) == "RemoteVault('https://vault.example:8443')"
    )


def test_a_vault_or_what_is_in_front_of_it_that_can_t_answer_said_nothing_whatever_code_it_gives(engine, tmp_path):
    """A 5xx is read by its status alone: a code with it (a proxy's, or a vault's own) says nothing more."""
    instance, token, claims = approval(engine, tmp_path)
    for status in (500, 501, 502, 503, 429):
        answers = {"code": "countersign_unsupported", "error": "the rail can't be checked"}

        def vault(method, path, body, headers, status=status, answers=answers):
            if path == "/v1/identity":
                return 200, {"vaultId": "vault-1", "key": "11" * 32}
            return status, answers

        remote = RemoteVault("https://vault.example", instance=instance, send=vault)
        with pytest.raises(EngineUnavailable):
            remote.countersign({"kind": "test", "token": token, "receipt": RECEIPT}, claims)
        with pytest.raises(EngineUnavailable):
            remote.check({"kind": "test", "token": token}, claims)
