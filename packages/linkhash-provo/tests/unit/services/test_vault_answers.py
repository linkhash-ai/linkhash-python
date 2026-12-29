"""What a vault answers a payment is checked before it is kept, through vault(): a countersignature that isn't the
vault's over this payment pays nothing, one that names another vault never takes that vault's place on a receipt, and a
policy the engine won't give the proof of is a refusal (never "unreachable", which an agent may pay through). Paid on
an event loop, a payment is held to the same checks. A vault's address carries nothing but where it is."""

import asyncio
import logging

import pytest

pytest.importorskip("eth_account", reason="install with: uv run --group x402 ...")

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from linkhash.core import canonicalize, sha256_hex_prefixed
from linkhash.core.services.protocol import http_sender
from support.policy_engine_stand_in import PolicyEngine
from support.vault_stand_in import StandInVault

from linkhash import provo
from linkhash.provo import LocalSigner, NotSent, policy, vault

SEED = bytes(range(32))
NET = "eip155:84532"
OWN_KEY = "0x" + "4c" * 32


@pytest.fixture
def engine():
    e = PolicyEngine(receipt_key=LocalSigner(SEED))
    yield e
    e.close()


@pytest.fixture
def stand_in():
    v = StandInVault()
    yield v
    v.close()


@pytest.fixture
def limits(engine, tmp_path, monkeypatch):
    (tmp_path / "keys").mkdir()
    (tmp_path / "keys" / "agent.seed").write_text(SEED.hex() + "\n")
    (tmp_path / "keys" / "evm.key").write_text(OWN_KEY + "\n")
    monkeypatch.chdir(tmp_path)
    return policy(
        url=engine.url,
        enrollment_token=engine.token(),
        instance_key=tmp_path / "instance.json",
        instrument="research-wallet",
    )


OWN = {
    "agent": {"name": "a", "receipt_signing_key": "keys/agent.seed"},
    "x402": {"networks": [{"network": NET, "payer_key": "keys/evm.key"}]},  # the agent's own key, in its config
}


def own_key_pays(limits, seller, key: str, keys) -> provo.Payment:
    return provo.pay(seller.url, rails=provo.setup(OWN, vault=keys, policy=limits), idempotency_key=key, prev_hash=None)


def rewritten(vault_url: str, change):
    """The vault, reached through a network that rewrites each countersignature it answers with."""
    real = http_sender(vault_url, 5.0)

    def send(method, path, body, headers):
        status, answer = real(method, path, body, headers)
        if isinstance(answer, dict) and isinstance(answer.get("countersignature"), dict):
            answer = {**answer, "countersignature": change(answer["countersignature"])}
        return status, answer

    return send


def resigned(statement: dict, key: Ed25519PrivateKey) -> dict:
    hashed = sha256_hex_prefixed(canonicalize(statement))
    return {"statement": statement, "signature": "ed25519:" + key.sign(hashed.encode()).hex()}


@pytest.fixture
def own_address(stand_in):
    from eth_account import Account

    stand_in.own.add(Account.from_key(OWN_KEY).address)


def test_an_answer_that_isn_t_the_vault_s_countersignature_pays_nothing(limits, stand_in, seller, own_address):
    """Catches whatever a vault (or what is in between) answers with taken as its countersignature, and paid on."""
    keys = vault(policy=limits, countersign_url=stand_in.url, send=rewritten(stand_in.url, lambda c: {"type": "x"}))
    p = own_key_pays(limits, seller, "k-1", keys)
    assert p.receipt is not None and p.receipt.status != "settled"
    assert "isn't its countersignature" in p.receipt.to_dict()["outcome"]["error"]["message"] and seller.paid == 0


def test_a_policy_the_engine_won_t_give_the_proof_of_pays_nothing_even_while_paying_when_unreachable(
    limits, stand_in, engine, seller, own_address
):
    """The vault asks for the policy's proof and the engine has none (404). Catches that read as "the vault can't be
    reached", which an agent that pays while it is unreachable pays through, under a policy nobody published."""
    engine.unpublished = True
    keys = vault(policy=limits, countersign_url=stand_in.url, pay_when_unreachable=True)
    p = own_key_pays(limits, seller, "k-1", keys)
    assert p.receipt is not None and p.receipt.status != "settled"
    assert "no proof that the policy was published" in p.receipt.to_dict()["outcome"]["error"]["message"]
    assert not stand_in.proofs and not stand_in.checked  # nothing was given the vault to check it by
    assert seller.paid == 0


def allowed(limits) -> tuple[str, dict, dict, dict]:
    """The engine's allow of one payment: (its token, its claims, the intent, the offer), as a vault is asked about."""
    from linkhash.core.decision_tokens import read

    from linkhash.provo import DecisionRequest, Rail

    intent = {"to": "api.example.com", "maxMoney": {"amount": "0.25", "currency": "USDC"}}
    offer = {"payTo": "0x" + "bb" * 20, "amount": "0.25", "asset": "USDC"}
    asked = DecisionRequest(policy_id="p", rail=Rail.X402, agent="a", idempotency_key="k-1", intent=intent,
                            offer=offer, spent={}, spent_today={}, held={})  # fmt: skip
    token = limits.engine.decide(asked).token
    return token, read(token)[1], intent, offer


@pytest.mark.parametrize("on_a_loop", [False, True], ids=["check", "acheck"])
def test_a_vault_that_can_t_say_who_it_is_is_out_of_reach_alike_on_an_event_loop_or_not(limits, stand_in, on_a_loop):
    """Its countersignature can't be checked without its identity key: nothing is sent, as for a vault out of reach.
    Catches check() and acheck() telling that apart: one passing the payment, the other not."""
    typed = {
        "domain": {"name": "USDC", "version": "2", "chainId": 84532, "verifyingContract": "0x" + "aa" * 20},
        "message": {"from": stand_in.wallet.address, "to": "0x" + "bb" * 20, "value": "250000", "validAfter": "0",
                    "validBefore": "9999999999", "nonce": "0x" + "00" * 32},
    }  # fmt: skip
    signed = {"typedData": typed, "signature": stand_in.sign_for({"typedData": typed})[0]["signature"]}
    keys, within = vault(policy=limits, countersign_url=stand_in.url), allowed(limits)
    stand_in.identity_down = True
    with pytest.raises(NotSent, match="who it is"):
        if on_a_loop:
            asyncio.run(keys.acheck("x402-evm", signed, within=within))
        else:
            keys.check("x402-evm", signed, within=within)


def test_a_vault_s_answer_naming_another_vault_never_takes_its_place_on_a_receipt(
    limits, stand_in, seller, own_address, caplog
):
    """A second vault answers with a settled countersignature that says it is by the first. Catches the first vault's
    countersignature replaced on the receipt by what the second answered."""
    keys = vault(policy=limits, countersign_url=stand_in.url)
    r = own_key_pays(limits, seller, "k-1", keys).receipt.to_dict()  # pyright: ignore[reportOptionalMemberAccess]
    [first] = r["countersignatures"]
    other = StandInVault(vault_id="vault-2")
    try:
        lying = rewritten(other.url, lambda c: resigned({**c["statement"], "by": "vault-1"}, other.identity))
        second = vault(policy=limits, countersign_url=other.url, send=lying)
        with caplog.at_level(logging.WARNING, logger="linkhash.provo"):
            assert second.countersign(r) == r and r["countersignatures"] == [first]
        assert "left off it" in caplog.text
    finally:
        other.close()


@pytest.mark.parametrize("named", ["url", "countersign_url"])
def test_a_vault_address_with_a_password_or_token_is_refused_and_never_logged(limits, caplog, named):
    with caplog.at_level(logging.DEBUG, logger="linkhash.provo"):
        for address in (
            "https://agent:S3CRET@vault.example",  # pragma: allowlist secret
            "http://vault.internal:8080/?token=S3CRET",
        ):
            with pytest.raises(ValueError) as refused:
                if named == "url":
                    vault(policy=limits, instrument="research-wallet", url=address)
                else:
                    vault(policy=limits, countersign_url=address)
            assert "S3CRET" not in str(refused.value)
    assert "S3CRET" not in caplog.text


def test_a_vault_is_logged_and_shown_by_where_it_is_and_nothing_more(limits, caplog):
    with caplog.at_level(logging.INFO, logger="linkhash.provo"):
        keys = vault(policy=limits, url="https://vault.example:8443/k3y-in-path", instrument="research-wallet")
        countersigning = vault(
            policy=limits, countersign_url="https://vault.example/k3y-in-path", pay_when_unreachable=True
        )
    assert (
        repr(keys) == "Vault('https://vault.example:8443')" and repr(countersigning) == "Vault('https://vault.example')"
    )
    assert "k3y-in-path" not in caplog.text and "https://vault.example:8443" in caplog.text


@pytest.mark.parametrize("signature", [None, 7, "not hex"], ids=["missing", "a number", "not hex"])
def test_a_vault_that_answers_no_signature_it_can_be_paid_with_pays_nothing_and_says_so(
    limits, stand_in, seller, signature
):
    """Catches a KeyError or TypeError out of the SDK's signer in place of the vault's answer refused."""
    real = http_sender(stand_in.url, 5.0)

    def unsigned(method, path, body, headers):
        status, answer = real(method, path, body, headers)
        if path == "/v1/authorize" and isinstance(answer, dict):
            answer = {k: v for k, v in answer.items() if k != "signature"}
            if signature is not None:
                answer["signature"] = signature
        return status, answer

    keys = vault(url=stand_in.url, policy=limits, instrument="research-wallet", send=unsigned)
    config = {
        "agent": {"name": "a", "receipt_signing_key": "keys/agent.seed"},
        "x402": {"networks": [{"network": NET}]},
    }
    rails = provo.setup(config, x402_signers=keys.x402_signers([NET]), vault=keys, policy=limits)
    p = provo.pay(seller.url, rails=rails, idempotency_key="k-1", prev_hash=None)
    assert p.receipt is not None and p.receipt.status != "settled"
    assert "(PolicyServiceError)" in p.receipt.to_dict()["outcome"]["error"]["message"]  # the vault's answer refused
    assert seller.paid == 0


@pytest.mark.parametrize("attached", [True, False], ids=["vault= given", "vault= left out"])
def test_a_vault_that_signs_without_countersigning_pays_nothing(limits, stand_in, seller, attached):
    """No approved countersignature, no payment (the service protocol). Catches a vault's signature used without it,
    which nothing after it would notice when setup() isn't given vault=."""
    real = http_sender(stand_in.url, 5.0)

    def uncountersigned(method, path, body, headers):
        status, answer = real(method, path, body, headers)
        if path == "/v1/authorize" and isinstance(answer, dict):
            answer = {k: v for k, v in answer.items() if k != "countersignature"}
        return status, answer

    keys = vault(url=stand_in.url, policy=limits, instrument="research-wallet", send=uncountersigned)
    config = {
        "agent": {"name": "a", "receipt_signing_key": "keys/agent.seed"},
        "x402": {"networks": [{"network": NET}]},
    }
    checks = keys if attached else None
    rails = provo.setup(config, x402_signers=keys.x402_signers([NET]), policy=limits, vault=checks)
    p = provo.pay(seller.url, rails=rails, idempotency_key="k-1", prev_hash=None)
    assert seller.paid == 0 and p.receipt is not None and p.receipt.status == "failed"
