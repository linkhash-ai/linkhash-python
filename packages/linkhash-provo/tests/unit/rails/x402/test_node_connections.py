"""The connections one set of rails keeps to a chain's node: the x402 SDK's Solana and TON schemes read the chain
through a client they keep, so pay() and apay() use one scheme per network for every payment, as the SDK means it."""

import asyncio
import base64
import gc
import json
import time

import pytest

pytest.importorskip("x402.mechanisms.svm", reason="install with: uv run --group x402 ...")
pytest.importorskip("x402.mechanisms.tvm", reason="install with: uv run --group x402 ...")

from solders.keypair import Keypair
from support.rpc_node import NodeRefuses, RpcNode
from support.servers import stop
from support.toncenter import toncenter
from support.values import present
from support.x402_seller import StubSeller
from x402.mechanisms.svm.constants import TOKEN_PROGRAM_ADDRESS, USDC_DEVNET_ADDRESS

from linkhash import provo
from linkhash.provo import NO_POLICY, LocalSigner

SOL, TON = "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1", "tvm:-3"
JETTON = "0:" + "ab" * 32


def _solana(method, params):
    """What a Solana payment reads: the token's account (6 decimals), and a recent blockhash."""
    if method == "getAccountInfo":
        mint = bytearray(82)
        mint[44], mint[45] = 6, 1
        data = [base64.b64encode(mint).decode(), "base64"]
        value = {
            "data": data,
            "executable": False,
            "lamports": 1,
            "owner": TOKEN_PROGRAM_ADDRESS,
            "rentEpoch": 0,
            "space": 82,
        }
    else:
        value = {"blockhash": str(Keypair().pubkey()), "lastValidBlockHeight": 9}
    return {"context": {"slot": 1, "apiVersion": "2.0.0"}, "value": value}


@pytest.fixture
def shop():
    with StubSeller() as s:
        yield s


# the SDK gives no way to close its Solana scheme's client, so Python closes it when the rails are collected
@pytest.mark.filterwarnings("ignore:unclosed:ResourceWarning")
def test_solana_payments_share_one_connection_and_read_the_token_once(shop, tmp_path):
    """Catches a scheme made for each payment: a connection each, left for the garbage collector to close, and the
    token looked up again every time."""
    shop.network, shop.asset, shop.pay_to = SOL, USDC_DEVNET_ADDRESS, str(Keypair().pubkey())
    shop.extra = {"feePayer": str(Keypair().pubkey())}
    (tmp_path / "sol.json").write_text(json.dumps(list(bytes(Keypair()))))
    (tmp_path / "sol.json").chmod(0o600)
    with RpcNode(_solana, keep_alive=True) as node:
        network = {"network": SOL, "payer_key": str(tmp_path / "sol.json"), "rpc_url": node.url}
        rails = provo.setup(
            {"agent": {"name": "a"}, "x402": {"networks": [network]}}, policy=NO_POLICY, signer=LocalSigner(bytes(32))
        )
        paid = [provo.pay(shop.url, rails=rails, idempotency_key=f"k{i}", prev_hash=None) for i in range(3)]
        paid.append(asyncio.run(provo.apay(shop.url, rails=rails, idempotency_key="k3", prev_hash=None)))
        assert [present(p.receipt).to_dict()["outcome"]["status"] for p in paid] == ["settled"] * 4
        assert node.counted.accepted == 1
        assert node.methods.count("getAccountInfo") == 1
        del rails, paid
        gc.collect()


def test_ton_payments_share_one_connection_that_the_rails_close(shop, monkeypatch):
    """Catches a scheme made for each payment, and rails that leave the connection open once closed. toncenter's
    answers can't be read here, so each payment ends after its first read, before anything is signed."""
    monkeypatch.setenv("TON_KEY", "ab" * 32)
    monkeypatch.setenv("TONCENTER_KEY", "toncenter-test-key")
    shop.network, shop.asset, shop.pay_to = TON, JETTON, "0:" + "cd" * 32
    shop.extra = {"areFeesSponsored": True}
    url, asked, server = toncenter(lambda path, params: {}, keep_alive=True)
    try:
        token = {"address": JETTON, "symbol": "TST", "decimals": 6}
        keys = {"payer_key": {"env": "TON_KEY"}, "toncenter_api_key": {"env": "TONCENTER_KEY"}}
        network = {"network": TON, **keys, "toncenter_url": url, "assets": [token]}
        rails = provo.setup(
            {"agent": {"name": "a"}, "x402": {"networks": [network]}}, policy=NO_POLICY, signer=LocalSigner(bytes(32))
        )
        for i in range(3):
            p = provo.pay(shop.url, rails=rails, idempotency_key=f"k{i}", prev_hash=None)
            assert present(p.receipt).to_dict()["outcome"]["status"] == "failed"
        assert shop.paid == 0 and len(asked) == 3
        assert server.accepted == 1
        rails.close()
        deadline = time.monotonic() + 5
        while server.ended == 0 and time.monotonic() < deadline:  # the server sees it on a thread of its own
            pass
        assert server.ended == 1
    finally:
        stop(server)


def test_a_balance_the_node_refuses_to_read_leaves_the_seller_s_reason(shop, monkeypatch):
    """The payer's balance is read when a dry run failed. Catches the connection of the node's refusal left open."""

    def over_its_limit(method, params):
        raise NodeRefuses(429)

    monkeypatch.setenv("EVM_KEY", "0x" + "4c" * 32)
    shop.mode, shop.refusal = "refuse", "the facilitator refused it: invalid_exact_evm_transaction_simulation_failed"
    with RpcNode(over_its_limit) as node:
        network = {"network": shop.network, "payer_key": {"env": "EVM_KEY"}, "rpc_url": node.url}
        with provo.setup(
            {"agent": {"name": "a"}, "x402": {"networks": [network]}}, policy=NO_POLICY, signer=LocalSigner(bytes(32))
        ) as rails:
            p = provo.pay(shop.url, rails=rails, idempotency_key="k", prev_hash=None)
        gc.collect()
        assert node.methods == ["eth_call"]
    outcome = present(p.receipt).to_dict()["outcome"]
    assert (outcome["status"], outcome["error"]["code"]) == ("failed", "counterparty_rejected")
