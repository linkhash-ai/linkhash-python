"""A payment by Permit2 from a wallet a vault holds: decided once, and whatever the x402 SDK asks the wallet to sign for
it is asked of the vault under that one approval. The SDK, the engine's protocol and the vault's are the real ones; the
engine, the vault and the chain's node are stand-ins."""

import asyncio
from typing import Any

import pytest

pytest.importorskip("eth_account", reason="install with: uv run --group x402 ...")
pytest.importorskip("x402", reason="install with: uv run --group x402 ...")

from eth_account import Account
from eth_account.messages import encode_typed_data
from service_stand_ins.engine import claims_of
from support.policy_engine_stand_in import PolicyEngine
from support.rpc_node import RpcNode
from support.vault_stand_in import StandInVault
from support.x402_seller import USDC
from x402.extensions.eip2612_gas_sponsoring import declare_eip2612_gas_sponsoring_extension
from x402.mechanisms.evm.constants import EIP2612_PERMIT_TYPES, PERMIT2_ADDRESS, PERMIT2_WITNESS_TYPES

from linkhash import provo
from linkhash.provo import LocalSigner, policy, vault, verify

SEED = bytes(range(32))
NET, CHAIN = "eip155:84532", 84532
GASLESS = "eip2612GasSponsoring"
PRICE = 10_000


class Token:
    """What a node says of the token's contract: the wallet's allowance to Permit2, and its next permit's number."""

    def __init__(self):
        self.allowance, self.nonce = 0, 7

    def __call__(self, method: str, params: list) -> str:
        if method == "eth_chainId":
            return hex(CHAIN)
        assert method == "eth_call" and params[0]["to"].lower() == USDC.lower()
        if params[0]["data"].startswith("0xdd62ed3e"):
            return f"0x{self.allowance:064x}"
        return f"0x{self.nonce:064x}"


@pytest.fixture
def engine():
    instruments = {"research-wallet": {"rails": ["x402"], "reference": None}}
    e = PolicyEngine(receipt_key=LocalSigner(SEED), instruments=instruments)
    yield e
    e.close()


@pytest.fixture
def stand_in():
    v = StandInVault()
    yield v
    v.close()


@pytest.fixture
def token():
    return Token()


@pytest.fixture
def node(token):
    n = RpcNode(token)
    yield n
    n.close()


@pytest.fixture
def limits(engine, tmp_path):
    return policy(
        url=engine.url,
        enrollment_token=engine.token(),
        instance_key=tmp_path / "instance.json",
        instrument="research-wallet",
    )


@pytest.fixture
def rails(limits, stand_in, seller, node, tmp_path, monkeypatch):
    """rails(rpc=…): set up through the engine and the vault, with a seller whose token moves by Permit2."""
    (tmp_path / "keys").mkdir()
    (tmp_path / "keys" / "agent.seed").write_text(SEED.hex() + "\n")
    monkeypatch.chdir(tmp_path)
    seller.extra = {"name": "USDC", "version": "2", "assetTransferMethod": "permit2"}
    seller.extensions = declare_eip2612_gas_sponsoring_extension()
    keys = vault(url=stand_in.url, policy=limits, instrument="research-wallet")

    def made(rpc: str | None = node.url):
        network = {"network": NET, **({"rpc_url": rpc} if rpc else {})}
        config = {
            "agent": {"name": "a", "receipt_signing_key": "keys/agent.seed"},
            "x402": {"networks": [network]},
        }
        return provo.setup(config, x402_signers=keys.x402_signers([NET]), vault=keys, policy=limits)

    return made


def pay(seller, rails, key: str = "k-1", *, awaited: bool = False):
    """One payment, by pay() or by apay()."""
    if awaited:
        return asyncio.run(provo.apay(seller.url, rails=rails, idempotency_key=key, prev_hash=None))
    return provo.pay(seller.url, rails=rails, idempotency_key=key, prev_hash=None)


def paid(seller, rails, **kw) -> dict:
    """The receipt of a payment that settles."""
    receipt = pay(seller, rails, **kw).receipt
    assert receipt is not None and receipt.status == "settled"
    return receipt.to_dict()


def recovered(types: Any, domain: dict, message: dict, signature: str) -> str:
    return Account.recover_message(
        encode_typed_data(domain_data=domain, message_types=types, message_data=message), signature=signature
    )


@pytest.mark.parametrize("awaited", [False, True])
def test_one_decision_covers_all_the_wallet_signs_for_the_payment(rails, seller, engine, stand_in, token, awaited):
    paid(seller, rails(), awaited=awaited)
    [(decision, amount, *_)] = engine.approved
    assert amount == "0.01" and {claims_of(b["token"])["decisionId"] for b in stand_in.authorized} == {decision}
    assert {b["offer"]["transferMethod"] for b in stand_in.authorized} == {"permit2"}
    [sent] = seller.payloads
    info, wallet = sent.extensions[GASLESS]["info"], stand_in.wallet.address
    assert info["from"] == wallet and info["spender"] == PERMIT2_ADDRESS and info["asset"] == USDC
    message = {
        "owner": info["from"],
        "spender": info["spender"],
        "value": PRICE,
        "nonce": token.nonce,
        "deadline": int(info["deadline"]),
    }
    domain = {"name": "USDC", "version": "2", "chainId": CHAIN, "verifyingContract": USDC}
    assert info["amount"] == str(PRICE) and info["nonce"] == str(token.nonce)
    assert recovered(EIP2612_PERMIT_TYPES, domain, message, info["signature"]) == wallet
    by = sent.payload["permit2Authorization"]
    message = {
        "permitted": {"token": by["permitted"]["token"], "amount": int(by["permitted"]["amount"])},
        "spender": by["spender"],
        "nonce": int(by["nonce"]),
        "deadline": int(by["deadline"]),
        "witness": {"to": by["witness"]["to"], "validAfter": int(by["witness"]["validAfter"])},
    }
    permit2 = {"name": "Permit2", "chainId": CHAIN, "verifyingContract": PERMIT2_ADDRESS}
    assert recovered(PERMIT2_WITNESS_TYPES, permit2, message, sent.payload["signature"]) == wallet


def test_the_receipt_says_the_token_moves_by_permit2_and_verifies(rails, seller, limits):
    r = paid(seller, rails())
    assert r["offer"]["transferMethod"] == "permit2"
    assert verify([r], [LocalSigner(SEED).public_key()], policy_service_keys=limits.engine.decision_keys()).ok
    seller.extra = {"name": "USDC", "version": "2"}
    assert "transferMethod" not in paid(seller, rails(), key="k-2")["offer"]


def test_the_vault_is_sent_every_integer_as_a_decimal_string(rails, seller, stand_in):
    paid(seller, rails())

    def numbers(value: Any) -> list:
        if isinstance(value, dict):
            return [n for v in value.values() for n in numbers(v)]
        return [value] if isinstance(value, (int, float)) else []

    messages = [b["typedData"]["message"] for b in stand_in.authorized]
    assert messages[0]["permitted"]["amount"] == str(PRICE)
    assert [numbers(m) for m in messages] == [[], []]


def test_a_wallet_that_needs_no_allowance_signs_the_payment_alone(rails, seller, stand_in, token):
    token.allowance = PRICE
    paid(seller, rails())
    assert [b["typedData"]["primaryType"] for b in stand_in.authorized] == ["PermitWitnessTransferFrom"]


@pytest.mark.parametrize("awaited", [False, True])
def test_a_refused_payment_has_nothing_signed(rails, seller, engine, stand_in, awaited):
    engine.refuse = "not_allowed"
    with pytest.raises(provo.PolicyBlocked):
        pay(seller, rails(), awaited=awaited)
    assert seller.payloads == [] and stand_in.authorized == []


def test_a_wallet_whose_agent_keeps_the_key_has_its_payment_by_permit2_checked(
    limits, stand_in, seller, rails, node, monkeypatch
):
    key = "0x" + "5e" * 32
    monkeypatch.setenv("OWN_KEY", key)
    stand_in.own.add(Account.from_key(key).address)
    config = {
        "agent": {"name": "a", "receipt_signing_key": "keys/agent.seed"},
        "x402": {"networks": [{"network": NET, "payer_key": {"env": "OWN_KEY"}, "rpc_url": node.url}]},
    }
    keys = vault(countersign_url=stand_in.url, policy=limits)
    paid(seller, provo.setup(config, vault=keys, policy=limits))
    assert [b["typedData"]["primaryType"] for b in stand_in.checked] == ["PermitWitnessTransferFrom"]
