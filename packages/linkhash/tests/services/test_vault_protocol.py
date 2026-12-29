"""The client of a vault against a stand-in answering as the protocol says: its identity and an instrument's key,
an authorization with the policy's proof sent once asked for, a signed payment checked before it is sent, a settled
receipt countersigned (or why not), a read of what it made, and a vault served under a path."""

import asyncio

import pytest
from service_stand_ins.engine import EngineStandIn
from service_stand_ins.vault import RECEIPT_CODES, VaultStandIn

from linkhash.core import canonicalize, sha256_hex_prefixed
from linkhash.core.errors import EngineUnavailable, PolicyServiceError
from linkhash.core.services import Instance
from linkhash.core.services.protocol import (
    Engine,
    NotCountersigned,
    OutcomeMismatch,
    OutcomeNotSettledYet,
    OutcomeUncheckable,
    ReceiptNotApproved,
    RemoteVault,
)

ACTION = {"tool": "search", "query": "weather"}
RECEIPT = {"receiptHash": "sha256:" + "ab" * 32, "amountSettled": {"amount": "0.05", "currency": "USDC"}}


@pytest.fixture
def engine():
    served = EngineStandIn()
    yield served
    served.close()


@pytest.fixture
def vault():
    served = VaultStandIn()
    yield served
    served.close()


def approval(engine: EngineStandIn, tmp_path) -> tuple[Instance, str, dict]:
    """An instance, and the engine's allow of the action for it: (instance, token, claims)."""
    instance = Instance(engine.url, key_file=tmp_path / "instance.json", enrollment_token=engine.token())
    hashed = sha256_hex_prefixed(canonicalize(ACTION))
    answer, claims = Engine(instance).evaluate(
        capability="research-tool", action=ACTION, action_hash=hashed, idempotency_key="k1"
    )
    return instance, answer["token"], claims


def test_an_authorization_carries_the_approved_countersignature_and_sends_the_proof_once(engine, vault, tmp_path):
    instance, token, claims = approval(engine, tmp_path)
    remote = RemoteVault(vault.url, instance=instance)
    answer = remote.authorize({"kind": "test", "token": token, "payload": {"to": "x"}}, claims)
    countersigned = answer["countersignature"]["statement"]
    assert answer["decisionId"] == claims["decisionId"] and countersigned["type"] == "vault.approved"
    assert countersigned["actionHash"] == claims["actionHash"] and countersigned["authorized"]
    assert vault.proofs and vault.proofs[0]["statement"]["body"]["version"] == claims["policyVer"]
    remote.authorize({"kind": "test", "token": token, "payload": {"to": "x"}}, claims)
    assert len(vault.proofs) == 1  # once per policy version
    assert remote.identity() == {"vaultId": "vault-1", "key": vault.public_key, "next": None}
    assert asyncio.run(remote.aidentity())["vaultId"] == "vault-1"


def test_an_instrument_s_key_is_asked_once_for_each_kind_and_network_and_kept(engine, vault, tmp_path):
    """A wallet's address differs by instrument, kind and network. Catches one of them left out of the request or of
    what is kept, so that one network is given another's address; and an address asked for again each time."""
    instance, _, _ = approval(engine, tmp_path)
    remote = RemoteVault(vault.url, instance=instance)
    asked = [
        ("research-tool", "x402-tvm", "tvm:-3"),
        ("research-tool", "x402-tvm", "tvm:-239"),
        ("research-tool", "x402-svm", None),
        ("other-tool", "x402-svm", None),
    ]
    for _ in range(2):
        assert [remote.key_of(*one)["address"] for one in asked] == [vault.address(*one)["address"] for one in asked]
        assert remote.address("other-tool", "x402-svm") == vault.address("other-tool", "x402-svm", None)["address"]
    assert vault.addressed == asked


def test_a_vault_that_doesn_t_hold_an_instrument_or_doesn_t_answer_says_so(engine, tmp_path):
    instance, token, claims = approval(engine, tmp_path)
    nowhere = RemoteVault(engine.url, instance=instance)  # an engine is no vault: it knows none of these
    with pytest.raises(PolicyServiceError, match="doesn't hold"):
        nowhere.address("research-tool")
    with pytest.raises(EngineUnavailable, match="who it is"):
        nowhere.identity()
    with pytest.raises(EngineUnavailable, match="who it is"):  # what its countersignature would be checked against
        nowhere.authorize({"kind": "test", "token": token}, claims)
    with pytest.raises(PolicyServiceError, match="didn't answer"):
        nowhere.read({"kind": "test", "token": token, "read": "card"}, claims)


def test_a_payment_signed_with_the_vault_s_key_is_countersigned_before_it_is_sent(engine, vault, tmp_path):
    instance, token, claims = approval(engine, tmp_path)
    remote = RemoteVault(vault.url, instance=instance)
    signed = remote.authorize({"kind": "test", "token": token, "payload": {"to": "x"}}, claims)
    body = {"kind": "test", "token": token, "payload": {"to": "x"}, "signature": signed["signature"]}
    assert remote.check(body, claims)["countersignature"]["statement"]["type"] == "vault.approved"
    assert asyncio.run(remote.acheck(body, claims))["decisionId"] == claims["decisionId"]
    with pytest.raises(NotCountersigned, match="approved instrument"):
        remote.check({**body, "payload": {"to": "y"}}, claims)
    vault.checks = "down"
    with pytest.raises(EngineUnavailable):
        remote.check(body, claims)


def test_a_settled_receipt_is_countersigned_or_the_vault_says_why_not(engine, vault, tmp_path):
    instance, token, claims = approval(engine, tmp_path)
    remote = RemoteVault(vault.url, instance=instance)
    body = {"kind": "test", "token": token, "receipt": RECEIPT}
    settled = remote.countersign(body, claims)["statement"]
    assert settled["type"] == "vault.settled" and settled["receiptHash"] == RECEIPT["receiptHash"]
    assert settled["settled"] == {"amount": "0.05", "unit": "USDC"} and "payment" in settled
    assert asyncio.run(remote.acountersign(body, claims))["statement"]["type"] == "vault.settled"
    for settles, raised in (
        ("mismatch", OutcomeMismatch),
        ("not_yet", OutcomeNotSettledYet),
        ("unsupported", OutcomeUncheckable),
        ("down", EngineUnavailable),
    ):
        vault.settles = settles
        with pytest.raises(raised):
            remote.countersign(body, claims)
    vault.settles = "refused"  # a refusal with no code of the protocol's: an error, never a mark on the receipt
    with pytest.raises(PolicyServiceError, match="HTTP 403") as refused:
        remote.countersign(body, claims)
    assert type(refused.value) is PolicyServiceError


@pytest.mark.parametrize("code", RECEIPT_CODES)
def test_a_receipt_not_signed_as_the_approval_allows_is_final(engine, vault, tmp_path, code):
    """The vault's 403 for a receipt not signed with a key the approval allows is its last word: ReceiptNotApproved,
    with its code. Catches it read as a failure to ask again (a plain PolicyServiceError), asked forever."""
    instance, token, claims = approval(engine, tmp_path)
    vault.settles = code
    with pytest.raises(ReceiptNotApproved) as refused:
        RemoteVault(vault.url, instance=instance).countersign(
            {"kind": "test", "token": token, "receipt": RECEIPT}, claims
        )
    assert refused.value.code == code and "isn't signed as the approval allows" in str(refused.value)


def test_what_the_vault_made_is_read_through_it(engine, vault, tmp_path):
    instance, token, claims = approval(engine, tmp_path)
    remote = RemoteVault(vault.url, instance=instance)
    with pytest.raises(PolicyServiceError, match="made nothing"):
        remote.read({"kind": "test", "token": token, "read": "card"}, claims)
    remote.authorize({"kind": "test", "token": token, "payload": {"to": "x"}}, claims)
    assert remote.read({"kind": "test", "token": token, "read": "card"}, claims)["card"]["id"].startswith("card_")


def test_a_vault_served_under_a_path_is_signed_for_with_its_path(engine, tmp_path):
    """A path in the vault's address is signed in front of each request's path, as it is sent. Catches the path
    signed without it, which a vault that sees the whole path refuses (401)."""
    vault = VaultStandIn(prefix="/vault")
    try:
        instance, token, claims = approval(engine, tmp_path)
        answer = RemoteVault(vault.url, instance=instance).authorize(
            {"kind": "test", "token": token, "payload": {"to": "x"}}, claims
        )
        assert answer["decisionId"] == claims["decisionId"]
    finally:
        vault.close()


def test_a_request_signed_by_another_instance_is_refused(engine, vault, tmp_path):
    _, token, claims = approval(engine, tmp_path)
    other = Instance(engine.url, key_file=tmp_path / "other.json", enrollment_token=engine.token())
    with pytest.raises(PolicyServiceError, match="HTTP 403"):
        RemoteVault(vault.url, instance=other).authorize({"kind": "test", "token": token, "payload": {}}, claims)
