"""Every rail signs through the signer interface. Each SDK's signer, made over a key held by
name (_key_ring.py), signs exactly as the SDK's own signer does with the same key, so nothing a seller or a chain sees
changes: x402's on EVM (typed data, transactions), Solana and TON, MPP's Tempo account (transactions, hashes), and the
receipt key. And a key held elsewhere, by a stand-in for a KMS that the config names as {"signer": "<ref>"}, pays: x402
on EVM, a batch-settlement channel, an MPP charge and an MPP session, each receipt signed by the stand-in too. Solana's
and TON's payments are the live tests' (no stand-in seller here); their signatures are pinned here. A key the rails
don't take through the interface (Stripe's secret key, say) refuses to be named so."""

import asyncio

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 --group rails ...")
pytest.importorskip("mpp", reason="install with: uv run --group x402 --group rails ...")

from eth_account import Account
from linkhash.core.signers import ED25519, SECP256K1
from linkhash.core.signing import LocalSigner
from support.mpp_seller import StubMppSeller
from support.mpp_session import CHAIN, PATH_USD, SessionSeller, TempoNode
from support.values import present
from support.x402_batch import BatchNode, BatchSeller

from linkhash import provo
from linkhash.provo import NO_POLICY, verify

SEED, EVM_HEX = bytes(range(32)), "0x" + "4c" * 32
EVM_KEY = bytes.fromhex(EVM_HEX[2:])
NET, SOL, TON = "eip155:84532", "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1", "tvm:-3"


def rails_holding(network: str, entry: dict):
    """A setup() whose config holds the network's payer key (its environment does): rails.keyed_signer holds it as
    "x402:<network>"."""
    return provo.setup(
        {"agent": {"name": "a"}, "x402": {"networks": [{"network": network, **entry}]}},
        policy=NO_POLICY,
        signer=LocalSigner(SEED),
    )


def test_an_evm_key_held_by_name_signs_typed_data_and_transactions_as_the_sdk_s_signer_does():
    from x402.mechanisms.evm.signers import EthAccountSignerWithRPC
    from x402.mechanisms.evm.types import TypedDataDomain, TypedDataField

    mine = provo.x402_signer(
        LocalSigner.keys_only(keys={"wallet": EVM_KEY}), "wallet", NET, rpc_url="http://127.0.0.1:9"
    )
    sdk = EthAccountSignerWithRPC(Account.from_key(EVM_HEX), "http://127.0.0.1:9")
    assert mine.address == sdk.address
    domain = TypedDataDomain(
        name="USDC", version="2", chain_id=84532, verifying_contract="0x036CbD53842c5426634e7929541eC2318f3dCF7e"
    )
    types = {
        "TransferWithAuthorization": [
            TypedDataField(name=n, type=t)
            for n, t in (
                ("from", "address"),
                ("to", "address"),
                ("value", "uint256"),
                ("validAfter", "uint256"),
                ("validBefore", "uint256"),
                ("nonce", "bytes32"),
            )
        ]
    }
    message = {
        "from": sdk.address,
        "to": "0x" + "22" * 20,
        "value": 10000,
        "validAfter": 0,
        "validBefore": 2**40,
        "nonce": b"\x07" * 32,
    }
    signed = mine.sign_typed_data(domain, types, "TransferWithAuthorization", message)
    assert signed == sdk.sign_typed_data(domain, types, "TransferWithAuthorization", message)
    tx = {
        "type": 2,
        "chainId": 84532,
        "nonce": 3,
        "to": "0x" + "33" * 20,
        "value": 0,
        "data": "0x",
        "gas": 50_000,
        "maxFeePerGas": 2_000_000_000,
        "maxPriorityFeePerGas": 1_000_000,
    }
    assert mine.sign_transaction(tx) == sdk.sign_transaction(tx)


def test_a_solana_key_held_by_name_signs_messages_and_transactions_as_the_sdk_s_signer_does(monkeypatch):
    from solders.hash import Hash
    from solders.keypair import Keypair
    from solders.message import MessageV0
    from solders.pubkey import Pubkey
    from solders.signature import Signature
    from solders.system_program import TransferParams, transfer
    from solders.transaction import VersionedTransaction
    from x402.mechanisms.svm.signers import KeypairSigner

    keypair = Keypair.from_seed(bytes([5] * 32))
    mine = provo.x402_signer(LocalSigner.keys_only(keys={"sol": bytes([5] * 32)}), "sol", SOL)
    sdk = KeypairSigner(keypair)
    monkeypatch.setenv("SOL_B58", str(keypair))  # its base58, as a config holds it
    held = rails_holding(SOL, {"payer_key": {"env": "SOL_B58"}})
    assert provo.x402_signer(held.keyed_signer, "x402:" + SOL, SOL).address == sdk.address
    assert mine.address == sdk.address and mine.keypair.sign_message(b"m") == keypair.sign_message(b"m")
    pay = transfer(TransferParams(from_pubkey=keypair.pubkey(), to_pubkey=Pubkey.default(), lamports=1))
    message = MessageV0.try_compile(keypair.pubkey(), [pay], [], Hash.default())
    unsigned = VersionedTransaction.populate(message, [Signature.default()])
    assert bytes(mine.sign_transaction(unsigned)) == bytes(VersionedTransaction(message, [keypair]))


def test_a_ton_key_held_by_name_is_the_sdk_s_wallet_and_signs_as_it_does(monkeypatch):
    from x402.mechanisms.tvm.signers import WalletV5R1Config, WalletV5R1MnemonicSigner

    key = "11" * 32
    sdk = WalletV5R1MnemonicSigner(WalletV5R1Config.from_private_key(TON, key))
    monkeypatch.setenv("TON_KEY", key)
    monkeypatch.setenv("TONCENTER_KEY", "toncenter-test-key")
    held = rails_holding(TON, {"payer_key": {"env": "TON_KEY"}, "toncenter_api_key": {"env": "TONCENTER_KEY"}})
    mine = provo.x402_signer(held.keyed_signer, "x402:" + TON, TON)
    assert (mine.address, mine.wallet_id, mine.network) == (sdk.address, sdk.wallet_id, sdk.network)
    assert mine.api_key is None  # yours to give (toncenter_api_key=); setup() gives the config's
    assert mine.state_init.serialize().hash == sdk.state_init.serialize().hash
    assert mine.sign_message(bytes(range(32))) == sdk.sign_message(bytes(range(32)))


def test_a_tempo_key_held_by_name_signs_transactions_and_hashes_as_pympp_s_account_does():
    from mpp.methods.tempo import TempoAccount
    from pytempo.models import Call, TempoTransaction

    sdk = TempoAccount.from_key(EVM_HEX)
    mine = provo.tempo_account(LocalSigner.keys_only(keys={"tempo": EVM_KEY}), "tempo")
    assert mine.address == sdk.address and mine.sign_hash(bytes(range(32))) == sdk.sign_hash(bytes(range(32)))
    tx = TempoTransaction.create(
        chain_id=42431,
        gas_limit=100_000,
        max_fee_per_gas=1,
        max_priority_fee_per_gas=1,
        nonce=0,
        nonce_key=1,
        fee_token="0x20c0000000000000000000000000000000000001",
        valid_before=10**10,
        calls=(Call.create(to="0x20c0000000000000000000000000000000000001", value=0, data=b"\x01"),),
    )
    # pytempo declares its key as the raw key's hex; the signing step installed takes one held by name
    assert tx.sign(mine.private_key).encode() == tx.sign(sdk.private_key).encode()  # pyright: ignore[reportArgumentType]


def test_a_receipt_key_held_by_name_signs_as_the_local_signer():
    mine = provo.receipt_signer(LocalSigner(SEED), "receipt")
    local = LocalSigner(SEED)
    assert (mine.sign(b"r"), mine.fingerprint, mine.kind) == (local.sign(b"r"), local.fingerprint, "local")


class StandIn:
    """A signer of the interface standing in for a KMS: its keys by its own names, each use counted."""

    backend = "stand-in"

    def __init__(self, keys: dict[str, bytes]):
        self._held, self.used = LocalSigner.keys_only(keys=keys), []

    def backend_of(self, ref: str) -> str:
        return self.backend

    def public_key_of(self, ref: str, curve: str) -> bytes:
        return self._held.public_key_of(ref, curve)

    def sign_with(self, ref: str, curve: str, data: bytes, context: dict) -> bytes:
        self.used.append((ref, curve))
        return self._held.sign_with(ref, curve, data, context)

    def secret(self, ref: str) -> str:
        return self._held.secret(ref)


def held(**more) -> tuple[StandIn, dict]:
    """(the stand-in, a config naming every key in it)."""
    stand_in = StandIn({"receipts": SEED, "wallet": EVM_KEY})
    return stand_in, {"agent": {"name": "route-agent", "receipt_signing_key": {"signer": "receipts"}}, **more}


def test_an_x402_payment_and_its_receipt_are_signed_by_a_key_held_elsewhere(seller):
    stand_in, config = held(x402={"networks": [{"network": NET, "payer_key": {"signer": "wallet"}}]})
    rails = provo.setup(config, policy=NO_POLICY, keyed_signer=stand_in)
    assert rails.signer.kind == "remote"
    p = provo.pay(seller.url, rails=rails, idempotency_key="k-1", prev_hash=None)
    assert p.ok and seller.paid == 1
    assert ("wallet", SECP256K1) in stand_in.used and ("receipts", ED25519) in stand_in.used
    assert verify([present(p.receipt).to_dict()], [rails.signer.public_key()]).ok


def test_a_key_the_config_names_as_held_elsewhere_needs_the_signer_that_holds_it():
    _, config = held(x402={"networks": [{"network": NET, "payer_key": {"signer": "wallet"}}]})
    with pytest.raises(ValueError, match=r"setup\(keyed_signer=…\)"):
        provo.setup(config, policy=NO_POLICY)


def test_a_key_the_rails_dont_take_through_the_interface_refuses_to_be_named_as_held_elsewhere():
    stand_in, config = held(stripe={"secret_key": {"signer": "stripe"}, "issuing": {}})
    with pytest.raises(ValueError, match=r"stripe\.secret_key: .* is for agent\.receipt_signing_key, a payer_key"):
        provo.setup(config, policy=NO_POLICY, keyed_signer=stand_in)


def test_an_x402_channel_s_deposit_and_vouchers_are_signed_by_a_key_held_elsewhere():
    node = BatchNode()
    seller = BatchSeller(node)
    try:
        network = {"network": NET, "payer_key": {"signer": "wallet"}, "batch_settlement": {}}
        stand_in, config = held(x402={"networks": [network]})
        rails = provo.setup(config, policy=NO_POLICY, keyed_signer=stand_in)
        opened = provo.pay(seller.url, rails=rails, channel="new", idempotency_key="k-0", prev_hash=None)
        again = provo.pay(seller.url, rails=rails, channel=opened.channel, idempotency_key="k-1", prev_hash=None)
        assert opened.ok and again.ok and seller.channels[present(opened.channel)]["charged"] == 20000
        assert stand_in.used.count(("wallet", SECP256K1)) >= 3  # the deposit, and a voucher each
    finally:
        seller.close()
        node.close()


def test_an_mpp_charge_and_session_are_signed_by_a_key_held_elsewhere():
    charges, node = StubMppSeller(), TempoNode()
    sessions = SessionSeller(node)
    try:
        method = {
            "chain_id": CHAIN,
            "payer_key": {"signer": "wallet"},
            "token_address": PATH_USD,
            "rpc_url": node.url,
            "session": {"max_deposit": "0.1"},
        }
        stand_in, config = held(mpp={"tempo": [method]})
        rails = provo.setup(config, policy=NO_POLICY, keyed_signer=stand_in)

        async def go():
            charged = await provo.apay(charges.url, rails=rails, idempotency_key="m-1", prev_hash=None)
            opened = await provo.apay(sessions.url, rails=rails, channel="new", idempotency_key="m-2", prev_hash=None)
            again = await provo.apay(
                sessions.url, rails=rails, channel=opened.channel, idempotency_key="m-3", prev_hash=None
            )
            return charged, opened, again

        charged, opened, again = asyncio.run(go())
        assert charged.ok and charges.paid == 1 and opened.ok and again.ok and sessions.served == 2
        assert stand_in.used.count(("wallet", SECP256K1)) >= 4  # the charge, the deposit, a voucher each
    finally:
        charges.close()
        sessions.close()
        node.close()
