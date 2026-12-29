"""OnChainChecks on a plain install: web3 comes with an extra, and a check that couldn't run must never pass."""

import sys

import pytest
from support.rpc_node import RpcNode

from linkhash.provo import OnChainChecks, check_on_chain

NET, TOKEN, PAYER, PAYEE = "eip155:84532", "0x" + "cc" * 20, "0x" + "aa" * 20, "0x" + "bb" * 20
X402 = {"rail": "x402", "network": NET, "asset": TOKEN, "payTo": PAYEE, "payer": PAYER, "amountAtomic": "10000"}
UCP = {
    "rail": "ucp",
    "x402Network": NET,
    "x402Asset": TOKEN,
    "x402PayTo": PAYEE,
    "x402Payer": PAYER,
    "x402AmountAtomic": "10000",
    "x402Nonce": "0x" + "11" * 32,
    "x402ValidBefore": "1790000000",
}


@pytest.mark.parametrize("detail", [X402, UCP], ids=["x402", "ucp"])
def test_a_check_without_web3_raises_rather_than_passing(monkeypatch, detail):
    """Catches a receipt nobody looked at, which verify() then passes."""
    monkeypatch.setitem(sys.modules, "web3", None)  # its import fails, as without it
    r = {"receiptId": "r", "outcome": {"status": "settled"}, "railReference": "0x" + "ab" * 32, "railDetail": detail}
    with pytest.raises(ImportError):
        OnChainChecks(rpc={NET: "http://127.0.0.1:9"}).check_chain([r])


def test_a_mismatch_already_found_isn_t_lost_with_the_missing_package(monkeypatch):
    """Solana needs no web3. Catches a run that raises, and so hides what is wrong."""
    monkeypatch.setitem(sys.modules, "web3", None)  # its import fails, as without it
    solana = "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1"
    detail = {**X402, "network": solana, "asset": "mint", "payTo": "payee", "payer": "payer"}
    settled = {"outcome": {"status": "settled"}, "railReference": "0x" + "ab" * 32}
    receipts = [{**settled, "receiptId": n, "railDetail": x} for n, x in (("sol", detail), ("evm", X402), ("ucp", UCP))]
    node = RpcNode(lambda method, params: {"meta": {"err": {"any": "failure"}}})
    try:
        report = check_on_chain(receipts, rpc={solana: node.url, NET: "http://127.0.0.1:9"}, scan_wallets=False)
    finally:
        node.close()
    assert [rid for rid, _ in report.mismatched] == ["sol"] and report.unanswered == ["evm", "ucp"]
