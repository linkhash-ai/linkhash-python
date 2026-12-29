"""check_on_chain on an MPP receipt: a charge paid on Tempo, asked of a stand-in node, must have moved the receipt's
amount of its token from its payer to the seller."""

import asyncio

import pytest

pytest.importorskip("mpp", reason="install with: uv run --group rails ...")
pytest.importorskip("web3", reason="install with: uv run --group x402 ...")

from support.mpp_seller import PATH_USD, PAYER, RECIPIENT, TX, StubMppSeller, payer
from support.rpc_node import RpcNode
from support.values import present

from linkhash.provo import NO_POLICY, LocalSigner, OnChainChecks, check_on_chain, payment, verify
from linkhash.provo.rails.mpp import attach

SIGNER = LocalSigner(bytes(range(32)))
TEMPO = "tempo:42431"
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"  # ERC-20 Transfer, as the chain has it
ELSE = "0x" + "99" * 20


def word(address: str) -> str:
    return "0x" + "0" * 24 + address[2:].lower()


@pytest.fixture
def receipt():
    """The receipt of a real charge of 0.01 pathUSD, paid to the stub seller."""
    seller = StubMppSeller()

    async def pay():
        with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
            await attach(SIGNER, [payer()], policy=NO_POLICY).get(seller.url)
        return present(p.receipt).to_dict()

    try:
        yield asyncio.run(pay())
    finally:
        seller.close()


@pytest.mark.parametrize(
    ("chain", "why"),
    [
        ({}, None),
        ({"amount": 1}, "didn't move 10000"),
        ({"to": ELSE}, "didn't move 10000"),
        ({"frm": ELSE}, "didn't move 10000"),
        ({"token": ELSE}, "moved none of token"),
        ({"status": "0x0"}, "failed"),
    ],
    ids=["as the receipt says", "other amount", "other payee", "other payer", "other token", "failed tx"],
)
def test_a_tempo_charge_is_held_to_what_its_transaction_moved(receipt, chain, why):
    """Catches an MPP receipt passed over as one no chain can be asked about, or checked without its payer or payee."""
    did = {"token": PATH_USD, "frm": PAYER, "to": RECIPIENT, "amount": 10000, "status": "0x1", **chain}
    moved = {
        "address": did["token"],
        "topics": [TRANSFER, word(did["frm"]), word(did["to"])],
        "data": hex(did["amount"]),
    }

    def answer(method, params):
        if method == "eth_getTransactionReceipt" and params == [TX]:
            return {"status": did["status"], "logs": [moved]}
        return None

    with RpcNode(answer) as node:
        report = check_on_chain([receipt], rpc={TEMPO: node.url}, scan_wallets=False)
        checked = verify([receipt], [SIGNER.public_key()], checks=[OnChainChecks(rpc={TEMPO: node.url})])
    if why is None:
        assert report.confirmed == [receipt["receiptId"]] and checked.ok
    else:
        assert [rid for rid, _ in report.mismatched] == [receipt["receiptId"]] and why in report.mismatched[0][1]
        assert not checked.ok and why in str(checked.error)
