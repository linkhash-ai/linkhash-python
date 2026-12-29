"""x402 on Solana and TON from a wallet a vault holds: the vault is sent the whole transaction, its signature is the one
the seller gets, and the signed payment is checked by the vault before it is sent."""

import base64
from types import SimpleNamespace

import pytest

pytest.importorskip("x402.mechanisms.svm", reason="install with: uv run --group x402 ...")
pytest.importorskip("x402.mechanisms.tvm", reason="install with: uv run --group x402 ...")

from linkhash.core.errors import PolicyServiceError
from nacl.signing import SigningKey
from pytoniq_core import Address, Cell, begin_cell
from pytoniq_core.tlb.transaction import MessageAny
from solders.keypair import Keypair
from solders.pubkey import Pubkey
from solders.signature import Signature
from solders.transaction import VersionedTransaction
from support.payments_vault import PaymentsVault
from support.policy_engine_stand_in import PolicyEngine
from support.rpc_node import RpcNode
from support.servers import stop
from support.toncenter import toncenter
from support.values import present
from x402.mechanisms.svm.constants import TOKEN_PROGRAM_ADDRESS, USDC_DEVNET_ADDRESS
from x402.mechanisms.tvm.codecs.w5 import (
    address_from_state_init,
    build_w5r1_state_init,
    make_w5r1_wallet_id,
    verify_w5_signature,
)

from linkhash import provo
from linkhash.provo import LocalSigner, policy, vault

SIGNER = LocalSigner(bytes(range(32)))
SOL, TON = "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1", "tvm:-3"
JETTON, JETTON_WALLET = "0:" + "ab" * 32, "0:" + "ef" * 32
SOLANA_KEY, TON_KEY = Keypair.from_seed(bytes([7]) * 32), SigningKey(bytes([9]) * 32)
TON_PUBLIC, WALLET_ID = bytes(TON_KEY.verify_key), make_w5r1_wallet_id(TON)


class ChainsVault(PaymentsVault):
    """A vault with a Solana wallet and a TON one."""

    def address(self, instrument, kind, network):
        if kind == "x402-svm":
            return {"address": str(SOLANA_KEY.pubkey())}
        address = address_from_state_init(build_w5r1_state_init(TON_PUBLIC, WALLET_ID), 0)
        return {"address": address, "walletId": WALLET_ID, "publicKey": TON_PUBLIC.hex()}

    def sign_for(self, body):
        if body["kind"] == "x402-svm":
            message = base64.b64decode(body["message"])
            return {"signature": bytes(SOLANA_KEY.sign_message(message)).hex()}, message.hex()
        signed, _ = ton_request(body["settlement"])
        return {"signature": TON_KEY.sign(signed).signature.hex()}, signed.hex()

    def signed_here(self, body):
        if body["kind"] == "x402-svm":
            message = base64.b64decode(body["message"])
            signature = Signature.from_bytes(bytes.fromhex(body["signatures"][str(SOLANA_KEY.pubkey())]))
            return message.hex() if signature.verify(SOLANA_KEY.pubkey(), message) else None
        signed, signature = ton_request(body["settlement"])
        return signed.hex() if verify_w5_signature(TON_PUBLIC, signed, signature) else None


def ton_request(settlement: str) -> tuple[bytes, bytes]:
    """(the hash a TON wallet signs, the signature) of a settlement: its body's last 512 bits are the signature."""
    message = MessageAny.deserialize(Cell.one_from_boc(base64.b64decode(settlement)).begin_parse())
    body = message.body.begin_parse()
    signature = body.copy().bits[-512:].tobytes()
    body.bits = body.bits[:-512]
    return begin_cell().store_slice(body).end_cell().hash, signature


def solana(method, params):
    """What a Solana payment reads: the token's account (6 decimals), and a recent blockhash."""
    if method == "getAccountInfo":
        mint = bytearray(82)
        mint[44], mint[45] = 6, 1
        value = {
            "data": [base64.b64encode(mint).decode(), "base64"],
            "executable": False,
            "lamports": 1,
            "owner": TOKEN_PROGRAM_ADDRESS,
            "rentEpoch": 0,
            "space": 82,
        }
    else:
        value = {"blockhash": str(Pubkey.from_bytes(bytes([3]) * 32)), "lastValidBlockHeight": 9}
    return {"context": {"slot": 1, "apiVersion": "2.0.0"}, "value": value}


def ton(path, params):
    """What a TON payment reads: the payer's jetton wallet, and its account, not on the chain yet."""
    if path.endswith("/runGetMethod"):
        wallet = begin_cell().store_address(Address(JETTON_WALLET)).end_cell()
        return {"exit_code": 0, "stack": [{"type": "cell", "value": base64.b64encode(wallet.to_boc()).decode()}]}
    return {"accounts": []}


@pytest.fixture
def stand_in():
    v = ChainsVault()
    yield v
    v.close()


@pytest.fixture
def limits(tmp_path):
    e = PolicyEngine(receipt_key=SIGNER, instruments={"wallet": {"rails": ["x402"], "reference": None}})
    yield policy(url=e.url, enrollment_token=e.token(), instance_key=tmp_path / "instance.json", instrument="wallet")
    e.close()


@pytest.fixture
def pay(seller, stand_in, limits, monkeypatch):
    """pay(network, key): the receipt of one payment to a seller on that network, from the vault's wallet."""
    monkeypatch.setenv("TONCENTER_KEY", "toncenter-test-key")
    node = RpcNode(solana)
    url, _, server = toncenter(ton)
    keys = vault(url=stand_in.url, policy=limits, instrument="wallet")

    def pay(network: str, key: str) -> dict:
        if network == SOL:
            seller.asset, seller.pay_to = USDC_DEVNET_ADDRESS, str(Keypair.from_seed(bytes([8]) * 32).pubkey())
            seller.extra = {"feePayer": str(Keypair.from_seed(bytes([6]) * 32).pubkey())}
            entry = {"network": SOL, "rpc_url": node.url}
        else:
            seller.asset, seller.pay_to, seller.extra = JETTON, "0:" + "cd" * 32, {"areFeesSponsored": True}
            token = {"address": JETTON, "symbol": "TST", "decimals": 6}
            entry = {"network": TON, "toncenter_url": url, "assets": [token]}
            entry["toncenter_api_key"] = {"env": "TONCENTER_KEY"}
        seller.network = network
        config = {"agent": {"name": "a"}, "x402": {"networks": [entry]}}
        signers = keys.x402_signers([network])
        with provo.setup(config, signer=SIGNER, x402_signers=signers, vault=keys, policy=limits) as rails:
            p = provo.pay(seller.url, rails=rails, idempotency_key=key, prev_hash=None)
        return present(p.receipt).to_dict()

    yield pay
    node.close()
    stop(server)


# the SDK gives no way to close its Solana scheme's client, so Python closes it when the rails are collected
@pytest.mark.filterwarnings("ignore:unclosed:ResourceWarning")
@pytest.mark.parametrize("network", [SOL, TON], ids=["solana", "ton"])
def test_the_vault_s_signature_pays_and_only_once_the_vault_has_checked_it(pay, seller, stand_in, network):
    """Catches a payment sent with a blank signature where the vault's goes, sent without the vault's check, or sent
    though the vault refused it."""
    paid = pay(network, "k-1")
    assert paid["outcome"]["status"] == "settled", paid["outcome"]
    assert len(stand_in.authorized) == len(stand_in.checked) == 1
    [payload] = seller.payloads
    if network == SOL:
        tx = VersionedTransaction.from_bytes(base64.b64decode(payload.payload["transaction"]))
        signature = tx.signatures[list(tx.message.account_keys).index(SOLANA_KEY.pubkey())]
        message = base64.b64decode(stand_in.authorized[0]["message"])
        assert signature.verify(SOLANA_KEY.pubkey(), message) and message.endswith(bytes(tx.message))
    else:
        assert verify_w5_signature(TON_PUBLIC, *ton_request(payload.payload["settlementBoc"]))
    stand_in.checks = "refused"
    refused = pay(network, "k-2")
    assert refused["outcome"]["status"] == "failed" and seller.paid == 1


def test_a_payment_on_a_network_the_vault_can_t_read_is_refused(stand_in, limits):
    """Catches one passed as checked when nothing of it was put to the vault."""
    keys = vault(url=stand_in.url, policy=limits, instrument="wallet")
    with pytest.raises(PolicyServiceError, match="a vault checks x402 on"):
        keys.check_x402(SimpleNamespace(network="algorand:mainnet", scheme="exact"), {"transaction": "AA=="})
    assert stand_in.checked == []
