"""What check_on_chain asks a chain's endpoint for. The stand-ins here answer as public ones do: only for the address,
token, times and page they were asked about, and with a refusal for more than they give at once. So a transfer missed,
or a stranger's listed, is a question asked wrong."""

from datetime import UTC, datetime

import pytest

pytest.importorskip("web3", reason="install with: uv run --group x402 ...")

from support.rpc_node import NodeError, RpcNode
from support.servers import stop
from support.toncenter import toncenter

from linkhash.provo import OnChainChecks, check_on_chain

AT = int(datetime(2026, 11, 8, 10, tzinfo=UTC).timestamp())  # when each receipt here was made
BEFORE, AFTER = 120, 600  # a wallet is listed from two minutes before its first receipt to ten after its last


@pytest.fixture(autouse=True)
def no_waits(slept):
    """A missing transaction is asked for again after a wait: here the waits are recorded, not slept."""
    return slept


def receipt(network, tx, token, payer, payee, rid="r1"):
    detail = {"rail": "x402", "network": network, "asset": token, "payTo": payee, "payer": payer}
    return {
        "receiptId": rid,
        "outcome": {"status": "settled"},
        "railReference": tx,
        "timestamps": {"createdAt": datetime.fromtimestamp(AT, UTC).isoformat().replace("+00:00", "Z")},
        "railDetail": {**detail, "amountAtomic": "10000"},
    }


# ---- EVM ---------------------------------------------------------------------------------------------------

NET = "eip155:84532"
USDC, OTHER_TOKEN = "0x036CbD53842c5426634e7929541eC2318f3dCF7e", "0x" + "33" * 20
PAYER, STRANGER, PAYEE = "0x" + "aa" * 20, "0x" + "55" * 20, "0x" + "bb" * 20
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
PAID_IN = 500  # the block of the receipt's own transfer; a block is mined every two seconds
MOST_BLOCKS = 100  # what Base Sepolia's public node lists at once


def evm_log(block, frm=PAYER, token=USDC, kind=0):
    return {
        "transactionHash": f"0x{kind:02x}" + f"{block:062x}",
        "blockNumber": hex(block),
        "address": token,
        "data": hex(10000),
        "topics": [TRANSFER, "0x" + frm[2:].rjust(64, "0"), "0x" + PAYEE[2:].rjust(64, "0")],
    }


def evm_answer(logs):
    """A node with these logs, that lists what a filter names, over MOST_BLOCKS at once at the most."""

    def answer(method, params):
        if method == "eth_blockNumber":
            return hex(2000)
        if method == "eth_getBlockByNumber":
            return {"timestamp": hex(AT + 2 * (int(params[0], 16) - PAID_IN))}
        if method == "eth_getTransactionReceipt":
            return {"status": "0x1", "logs": [e for e in logs if e["transactionHash"] == params[0]]}
        assert method == "eth_getLogs"
        asked = params[0]
        first, last = int(asked["fromBlock"], 16), int(asked["toBlock"], 16)
        if last - first + 1 > MOST_BLOCKS:
            raise NodeError(f"a block range of {MOST_BLOCKS} at the most")
        named = asked.get("address") or []
        tokens = [a.lower() for a in ([named] if isinstance(named, str) else named)]
        return [
            e
            for e in logs
            if first <= int(e["blockNumber"], 16) <= last
            and (not tokens or e["address"].lower() in tokens)
            and all(t is None or t == e["topics"][n] for n, t in enumerate(asked.get("topics") or []))
        ]

    return answer


def test_an_evm_wallet_s_own_transfers_of_the_token_are_listed_with_no_block_left_out():
    """The wallet moved the token in every block around the receipt. Catches a block between two requests that neither
    asks for, a payment just before the first receipt's time left out, a stranger's transfers or another token's
    listed as the wallet's, and requests for more blocks than a public node answers."""
    first, last = PAID_IN - BEFORE // 2, PAID_IN + AFTER // 2
    own = [evm_log(block) for block in range(first - 5, last + 6)]
    others = [evm_log(PAID_IN, frm=STRANGER, kind=1), evm_log(PAID_IN, token=OTHER_TOKEN, kind=2)]
    paid = receipt(NET, evm_log(PAID_IN)["transactionHash"], USDC, PAYER, PAYEE)
    with RpcNode(evm_answer([*own, *others])) as node:
        report = check_on_chain([paid], rpc={NET: node.url}, log_window_blocks=MOST_BLOCKS)
    assert report.confirmed == ["r1"] and report.unscanned == []
    unnamed = [evm_log(block)["transactionHash"] for block in range(first, last + 1) if block != PAID_IN]
    assert [u["tx"] for u in report.unrecognized] == unnamed


# ---- Solana ------------------------------------------------------------------------------------------------

SOL = "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1"
MINT, OTHER_MINT = "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU", "Other1111"  # pragma: allowlist secret (public)
MOST_SIGNATURES = 1000  # what a Solana node lists at once


class Solana:
    """A Solana node: wallets, {address: its transactions, newest first}; a transaction is (signature, when, the token
    it moved out of the wallet, or None for one that failed). late: how many times it doesn't find one yet."""

    def __init__(self, wallets, late=0):
        self.wallets, self.late = wallets, late

    def __call__(self, method, params):
        if method == "getSignaturesForAddress":
            address, options = params
            listed = [s for s, *_ in self.wallets.get(address, [])]
            assert options["limit"] <= MOST_SIGNATURES
            start = listed.index(options["before"]) + 1 if "before" in options else 0
            page = self.wallets.get(address, [])[start : start + options["limit"]]
            return [{"signature": s, "blockTime": at, "err": None if mint else {"x": 1}} for s, at, mint in page]
        assert method == "getTransaction"
        if self.late:
            self.late -= 1
            return None
        if params[1].get("maxSupportedTransactionVersion") != 0:  # as a node refuses every versioned transaction
            raise NodeError("Transaction version (0) is not supported by the requesting client")
        for address, made in self.wallets.items():
            for signature, _, mint in made:
                if signature == params[0]:
                    return self.moved(address, mint)
        return None

    @staticmethod
    def moved(payer, mint):
        def held(owner, amount):
            return {"owner": owner, "mint": mint, "uiTokenAmount": {"amount": str(amount)}}

        before, after = [held(payer, 50000), held("Payee111", 0)], [held(payer, 40000), held("Payee111", 10000)]
        return {"meta": {"err": None, "preTokenBalances": before, "postTokenBalances": after}}


def test_a_solana_wallet_s_transfers_of_the_token_are_listed_past_the_first_page():
    """A page and more of the wallet's newest transactions failed; its payments are further back. Catches the listing
    ending after one page, another address's transactions asked for, a versioned transaction the node refuses for want
    of the option that takes it, and another token's transfer listed as this one's."""
    failed = [(f"failed{n}", AT + 90, None) for n in range(MOST_SIGNATURES)]
    made = [("stray", AT + 60, MINT), ("other-token", AT + 30, OTHER_MINT), ("paid", AT, MINT)]
    wallets = {"Payer111": [*failed, *made], MINT: [("strangers", AT, MINT)]}
    with RpcNode(Solana(wallets)) as node:
        report = check_on_chain([receipt(SOL, "paid", MINT, "Payer111", "Payee111")], rpc={SOL: node.url})
    assert report.confirmed == ["r1"] and report.unscanned == []
    assert [u["tx"] for u in report.unrecognized] == ["stray"]


def test_two_solana_wallets_whose_addresses_differ_by_letter_case_are_both_listed():
    """Solana's addresses differ by case. Catches the second taken for the first, its transfers never looked at."""
    wallets = {
        name: [(f"stray-{name}", AT + 60, MINT), (f"paid-{name}", AT, MINT)] for name in ("Payer111", "payer111")
    }
    paid = [receipt(SOL, f"paid-{name}", MINT, name, "Payee111", rid=name) for name in wallets]
    with RpcNode(Solana(wallets)) as node:
        report = check_on_chain(paid, rpc={SOL: node.url})
    assert [u["tx"] for u in report.unrecognized] == ["stray-Payer111", "stray-payer111"]


def test_a_solana_node_that_lags_is_asked_again_before_a_transaction_is_missing(slept):
    """Catches a payment just made reported as one the chain doesn't have."""
    wallets = {"Payer111": [("paid", AT, MINT)]}
    paid = receipt(SOL, "paid", MINT, "Payer111", "Payee111")
    with RpcNode(Solana(wallets, late=2)) as node:
        report = check_on_chain([paid], rpc={SOL: node.url}, scan_wallets=False)
    assert report.confirmed == ["r1"] and slept == [1.0, 2.0]


# ---- TON ---------------------------------------------------------------------------------------------------

TON, JETTON = "tvm:-3", "0:" + "4a" * 32
PAYER_TON, PAYEE_TON = "0:" + "bf" * 32, "0:" + "82" * 32
TX, KEY = "aa" * 32, "toncenter-key-made-up"


def sent(trace, at, aborted=False):
    return {
        "trace_id": trace,
        "transaction_hash": f"jetton-{trace}",
        "transaction_now": at,
        "destination": PAYEE_TON,
        "amount": "10000",
        "transaction_aborted": aborted,
    }


@pytest.fixture
def ton():
    """ton(transfers, aborted=…, late=…) serves the wallet's transfers, newest first, with the payment's transaction
    made at AT in the trace "paid"; returns its URL and every ask, as (path, params, the API key sent)."""
    servers = []

    def serve(transfers, *, aborted=False, late=0):
        missing = [late]

        def answer(path, params):
            if path == "/transactions":
                if params["hash"] != TX or missing[0]:
                    missing[0] = max(missing[0] - 1, 0)
                    return {"transactions": []}
                made = {"account": PAYER_TON, "now": AT, "trace_id": "paid", "description": {"aborted": aborted}}
                return {"transactions": [made]}
            assert path == "/jetton/transfers"
            wanted = (params["owner_address"], params["jetton_master"], params["direction"])
            assert wanted == (PAYER_TON, JETTON, "out")
            first, last = int(params.get("start_utime", 0)), int(params.get("end_utime", 2**40))
            found = [t for t in transfers if first <= t["transaction_now"] <= last]
            start = int(params.get("offset", 0))
            return {"jetton_transfers": found[start : start + int(params["limit"])]}

        url, asked, server = toncenter(answer)
        servers.append(server)
        return url, asked

    yield serve
    for server in servers:
        stop(server)


PAID = receipt(TON, TX, JETTON, PAYER_TON, PAYEE_TON)


@pytest.mark.parametrize("what", ["transaction", "transfer"])
def test_a_ton_payment_that_was_aborted_is_a_mismatch(ton, what):
    """The payer's own transaction aborted, or the transfer it sent on. Catches money that never moved confirmed."""
    url, _ = ton([sent("paid", AT + 5, aborted=what == "transfer")], aborted=what == "transaction")
    report = check_on_chain([PAID], rpc={TON: url}, scan_wallets=False)
    assert report.confirmed == [] and [rid for rid, _ in report.mismatched] == ["r1"]
    assert "aborted" in report.mismatched[0][1]


def test_a_ton_wallet_s_transfers_are_asked_for_over_the_receipts_span(ton):
    """Catches a payment not found because the times asked for end before it, transfers from outside the receipts'
    span listed as unexplained, and one that was aborted listed as money moved."""
    strays = [sent("late", AT + AFTER + 1), sent("stray", AT + 60), sent("failed", AT + 50, aborted=True)]
    url, _ = ton([*strays, sent("paid", AT + 5), sent("early", AT - BEFORE - 1)])
    report = check_on_chain([PAID], rpc={TON: url})
    assert report.confirmed == ["r1"] and [u["trace"] for u in report.unrecognized] == ["stray"]


def test_a_ton_wallet_with_more_transfers_than_are_listed_is_unscanned(ton):
    """Catches a list cut off at its cap read as the whole of it: a transfer past it would never be mentioned."""
    url, _ = ton([sent("paid", AT + 5), *(sent(f"t{n}", AT - 100) for n in range(10_300))])
    report = check_on_chain([PAID], rpc={TON: url})
    assert report.unrecognized == [] and len(report.unscanned) == 1
    assert "not all listed" in report.unscanned[0][1]


def test_toncenter_s_key_is_sent_with_every_ask(ton):
    """By check_on_chain, for the payment and for its wallet, and by verify's OnChainChecks. Catches the key left out,
    and the asks then refused as over the limit for a caller without one."""
    url, asked = ton([sent("paid", AT + 5)])
    assert check_on_chain([PAID], rpc={TON: url}, toncenter_api_key=KEY).confirmed == ["r1"]
    assert {key for *_, key in asked} == {KEY} and len(asked) >= 3  # the transaction, its transfers, the wallet's
    asked.clear()
    assert OnChainChecks(rpc={TON: url}, toncenter_api_key=KEY).check_chain([PAID]) is None
    assert {key for *_, key in asked} == {KEY}


def test_toncenter_is_asked_again_before_a_transaction_is_missing(ton, slept):
    """Catches a payment just made reported as one the chain doesn't have."""
    url, _ = ton([sent("paid", AT + 5)], late=2)
    assert check_on_chain([PAID], rpc={TON: url}, scan_wallets=False).confirmed == ["r1"]
    assert slept == [1.0, 2.0]
