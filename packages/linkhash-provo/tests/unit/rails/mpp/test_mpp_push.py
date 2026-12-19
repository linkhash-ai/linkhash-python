"""pympp's own push mode (Tempo's charge, mode="push"), against a stand-in Tempo node: the premise of POV §10.2's
push-mode row. pympp broadcasts the transfer itself and hands the seller its hash only once the node's receipt says
it succeeded, so a seller's refusal after it comes after the money moved: Provo records failed · credential_invalid,
with railDetail.mode "push" and the transfer's hash, and policies keep its hold as spent. A transfer that reverted is
never handed over: nothing moved, and the receipt names no transfer. The other MPP tests pay through a stand-in payer
(support.mpp_seller.payer) that only names a hash; this one runs pympp's code, so a pympp release that hands over the
hash before its transfer succeeded fails here."""

import asyncio

import pytest

pytest.importorskip("mpp", reason="install with: uv run --group rails ...")

from mpp.methods.tempo import TempoAccount
from mpp.methods.tempo import client as tempo
from support.mpp_seller import PATH_USD, StubMppSeller
from support.rpc_node import NodeError, RpcNode

from linkhash import provo
from linkhash.provo import NO_POLICY, LocalSigner
from linkhash.provo.rails import mpp

CHAIN = 42431  # Tempo's testnet
PUSHED = "0x" + "ab" * 32  # the transfer's hash, as the node's receipt names it


def node_whose_transfer(status: str):
    """A Tempo node that answers what pympp's push mode asks: the chain, gas, and the broadcast's receipt (status
    "0x1": the transfer succeeded; "0x0": it reverted)."""

    def answer(method, params):
        if method == "eth_chainId":
            return hex(CHAIN)
        if method == "eth_gasPrice":
            return hex(1_000_000_000)
        if method == "eth_estimateGas":
            return hex(100_000)
        if method == "eth_sendRawTransactionSync":  # broadcast, and wait for the receipt
            return {"transactionHash": PUSHED, "status": status, "blockNumber": "0x10", "logs": []}
        raise NodeError(f"not answered: {method}")

    return RpcNode(answer)


@pytest.fixture
def seller():
    s = StubMppSeller()
    s.mode = "forbidden"  # it answers a paid request with a 403
    yield s
    s.close()


@pytest.mark.parametrize("status, paid", [("0x1", 1), ("0x0", 0)], ids=["transfer-succeeded", "transfer-reverted"])
def test_pympp_hands_over_a_pushed_transfer_only_once_it_succeeded(seller, status, paid):
    node = node_whose_transfer(status)
    try:
        method = tempo.charge(
            account=TempoAccount.from_key("0x" + "11" * 32),
            chain_id=CHAIN,
            currency=PATH_USD,
            rpc_url=node.url,
            max_amount="1",
            max_amount_decimals=6,
            mode="push",
        )
        http = mpp.attach(LocalSigner(bytes(range(32))), [method], policy=NO_POLICY)
        p = asyncio.run(provo.apay(seller.url, rails=[http], agent_name="a", idempotency_key="k", prev_hash=None))
    finally:
        node.close()
    assert "eth_sendRawTransactionSync" in node.methods
    assert seller.paid == paid  # the seller saw a hash only if the transfer moved
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert r["outcome"]["status"] == "failed" and not p.ok
    if paid:  # the money moved, then the seller's 403 refused the credential: still spent
        assert r["outcome"]["error"]["code"] == "credential_invalid"
        assert r["railDetail"]["mode"] == "push" and r["railDetail"]["txHash"] == PUSHED
    else:  # never handed to the seller: nothing moved, and no transfer is named
        assert "reverted" in r["outcome"]["error"]["message"] and "txHash" not in r["railDetail"]
