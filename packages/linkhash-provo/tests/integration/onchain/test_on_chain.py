"""check_on_chain / OnChainChecks: a settled receipt's transaction, asked of the chain (a stand-in JSON-RPC
node here): it must have succeeded and moved the receipt's amount of its token from its payer to its payee."""

import datetime
import gc
import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")

from eth_account import Account
from support.rpc_node import NodeRefuses
from support.sdks import needs
from support.servers import Served, stop
from support.toncenter import toncenter
from support.x402_seller import NET, PAYTO, TX, USDC
from x402 import x402ClientSync
from x402.mechanisms.evm.exact import register_exact_evm_client
from x402.mechanisms.evm.signers import EthAccountSigner

from linkhash.provo import NO_POLICY, LocalSigner, OnChainChecks, check_on_chain, verify
from linkhash.provo.rails.x402 import attach, payment

SEED = bytes(range(32))
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"  # ERC-20 Transfer, as the chain has it


def word(address: str) -> str:
    return "0x" + "0" * 24 + address[2:].lower()


class Node(Served):
    """A JSON-RPC node that knows some transaction receipts (tx hash -> receipt), or doesn't answer."""

    def __init__(self):
        self.receipts, self.down, self.lagging = {}, False, 0  # lagging: answers "not found" that many times
        node = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_POST(self):
                if node.down:
                    self.send_response(503)
                    self.end_headers()
                    return
                req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                result = node.receipts.get(req["params"][0]) if req["method"] == "eth_getTransactionReceipt" else None
                if node.lagging:  # a node behind the others, as behind a public RPC's load balancer
                    node.lagging, result = node.lagging - 1, None
                body = json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": result}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def moved(self, tx, *, token=USDC, frm, to=PAYTO, amount=10000, status="0x1"):
        log = {"address": token, "topics": [TRANSFER, word(frm), word(to)], "data": hex(amount)}
        self.receipts[tx] = {"status": status, "logs": [log]}


@pytest.fixture(autouse=True)
def no_waits(slept):
    """A missing transaction is asked for again after a wait: here the waits are recorded, not slept."""
    return slept


@pytest.fixture
def node():
    n = Node()
    yield n
    n.close()


def paid(seller):
    """One real x402 receipt from the stub seller: 0.01 USDC on Base Sepolia, railReference TX."""
    account = Account.create()
    client = x402ClientSync()
    register_exact_evm_client(client, EthAccountSigner(account))
    session = attach(LocalSigner(SEED), client, policy=NO_POLICY)
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        session.get(seller.url)
    assert p.receipt is not None
    return p.receipt.to_dict(), account.address


def test_a_settled_receipt_the_chain_backs_is_confirmed(seller, node):
    r, payer = paid(seller)
    node.moved(TX, frm=payer)
    report = check_on_chain([r], rpc={NET: node.url})
    assert report.ok and report.confirmed == [r["receiptId"]] and not report.unchecked


def test_a_v1_receipt_is_checked_with_the_rpc_keyed_by_caip2(seller, node):
    seller.version = 1  # its receipt names "base-sepolia"
    r, payer = paid(seller)
    node.moved(TX, frm=payer)
    rep = check_on_chain([r], rpc={NET: node.url}, scan_wallets=False)
    assert rep.ok and rep.confirmed == [r["receiptId"]], rep


def test_a_node_that_lags_is_asked_again_before_a_transaction_is_missing(seller, node, slept):
    """Public RPCs are often several nodes behind one URL, not all in sync: one "not found" isn't a mismatch."""
    r, payer = paid(seller)
    node.moved(TX, frm=payer)
    node.lagging = 2
    assert check_on_chain([r], rpc={NET: node.url}).confirmed == [r["receiptId"]]
    assert slept == [1.0, 2.0]  # found on the third ask: it waited 1 s, then 2 s
    slept.clear()
    node.lagging = 99  # it never finds it: then it's missing, after waits of 1, 2 and 4 s
    assert "no transaction" in check_on_chain([r], rpc={NET: node.url}).mismatched[0][1]
    assert slept == [1.0, 2.0, 4.0]


@pytest.mark.parametrize(
    "chain, why",
    [
        (lambda n, payer: None, "no transaction"),
        (lambda n, payer: n.moved(TX, frm=payer, status="0x0"), "failed"),
        (lambda n, payer: n.moved(TX, frm=payer, amount=1), "didn't move 10000"),
        (lambda n, payer: n.moved(TX, frm=payer, to="0x" + "99" * 20), "didn't move 10000"),
        (lambda n, payer: n.moved(TX, frm="0x" + "22" * 20), "didn't move 10000"),
        (lambda n, payer: n.moved(TX, frm=payer, token="0x" + "33" * 20), "moved none of token"),
    ],
    ids=["no tx", "failed tx", "other amount", "other payee", "other payer", "other token"],
)
def test_a_receipt_the_chain_doesnt_back_is_a_mismatch(seller, node, chain, why):
    r, payer = paid(seller)
    chain(node, payer)
    report = check_on_chain([r], rpc={NET: node.url})
    assert not report.ok and report.mismatched[0][0] == r["receiptId"] and why in report.mismatched[0][1]
    v = verify([r], [LocalSigner(SEED).public_key()], checks=[OnChainChecks(rpc={NET: node.url})])
    assert not v.ok and v.broken_at == r["receiptId"] and why in v.error  # as one of verify's layers


def test_what_cant_be_asked_is_unchecked_not_failed(seller, node):
    r, payer = paid(seller)
    report = check_on_chain([r], rpc={})  # no RPC for its network
    assert report.ok and report.unchecked == [(r["receiptId"], f"no RPC given for {NET}")]
    node.down = True
    report = check_on_chain([r], rpc={NET: node.url})
    assert report.ok and "didn't answer" in report.unchecked[0][1]
    card = {**r, "railDetail": {"rail": "card"}, "receiptId": "rcpt_card"}
    assert "names no transfer" in check_on_chain([card], rpc={NET: node.url}).unchecked[0][1]


def test_progress_tells_each_receipt_s_result_and_each_wallet_scan_as_it_goes(seller, node):
    """For a display: each settled receipt's result as soon as it's known, then each paying wallet's scan, in
    order. The report is the same without it."""
    r, payer = paid(seller)
    node.moved(TX, frm=payer)
    card = {**r, "railDetail": {"rail": "card"}, "receiptId": "rcpt_card"}
    steps: list[dict] = []
    report = check_on_chain([r, card], rpc={NET: node.url}, progress=steps.append)
    assert steps[:2] == [
        {"receiptId": r["receiptId"], "result": "confirmed", "why": None},
        {
            "receiptId": "rcpt_card",
            "result": "unchecked",
            "why": "card: its receipt names no transfer on a chain this reads",
        },
    ]
    scan = steps[2:]
    assert [s["result"] for s in scan][:1] == ["scanning"] and scan[0]["wallet"].lower() == f"{payer} on {NET}".lower()
    assert scan[1:] == [{"wallet": scan[0]["wallet"], "result": "unscanned", "why": report.unscanned[0][1]}]
    assert report == check_on_chain([r, card], rpc={NET: node.url})


def test_provo_verify_check_on_chain(seller, node, tmp_path, capsys):
    from cryptography.hazmat.primitives import serialization

    from linkhash.provo.cli import main

    r, payer = paid(seller)
    (tmp_path / "receipts.jsonl").write_text(json.dumps(r) + "\n")
    pub = (
        LocalSigner(SEED)
        .public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    )
    (tmp_path / "agent.pub").write_bytes(pub)
    argv = ["verify", str(tmp_path / "receipts.jsonl"), "--receipt-signer-key", str(tmp_path / "agent.pub")]
    assert main(argv) == 0 and "on-chain" not in capsys.readouterr().out  # offline unless asked

    node.moved(TX, frm=payer)
    assert main([*argv, "--check-on-chain", f"{NET}={node.url}"]) == 0
    assert "on-chain: 1 confirmed, 0 not backed by the chain, 0 not checked" in capsys.readouterr().out
    node.moved(TX, frm=payer, amount=1)
    assert main([*argv, "--check-on-chain", f"{NET}={node.url}"]) == 1
    assert "NOT BACKED at line 1" in capsys.readouterr().out
    assert main([*argv, "--check-on-chain", "eip155:84532"]) == 2  # no URL
    capsys.readouterr()
    node.down = True  # asked, and no answer: the check couldn't run, and nothing was confirmed
    assert main([*argv, "--check-on-chain", f"{NET}={node.url}"]) == 2
    assert "0 confirmed, 0 not backed by the chain, 1 not checked" in capsys.readouterr().out
    assert main([*argv, "--check-on-chain", f"eip155:1={node.url}"]) == 0  # not a network you asked about


class Chain(Node):
    """A node that also answers what the nonce search asks: block numbers and times, an authorization's state,
    and AuthorizationUsed logs."""

    def __init__(self):
        super().__init__()
        self.used, self.events, self.latest = {}, [], 1000
        self.t0 = 0  # block n was mined at t0 + 2n seconds: the test sets when
        node = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_POST(self):
                req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                m, p = req["method"], req["params"]
                if m == "eth_getTransactionReceipt":
                    result = node.receipts.get(p[0])
                elif m == "eth_blockNumber":
                    result = hex(node.latest)
                elif m == "eth_getBlockByNumber":  # block n was mined at n * 2 seconds after t0
                    result = {"timestamp": hex(node.t0 + int(p[0], 16) * 2)}
                elif m == "eth_call":  # authorizationState(payer, nonce)
                    result = "0x" + ("0" * 63 + "1" if p[0]["data"][-64:] in node.used else "0" * 64)
                elif m == "eth_getLogs":
                    lo, hi = int(p[0]["fromBlock"], 16), int(p[0]["toBlock"], 16)
                    result = [e for e in node.events if lo <= e["block"] <= hi and e["nonce"] == p[0]["topics"][2]]
                else:
                    result = None
                body = json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": result}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

        self.close()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()


def ucp_crypto_receipt(nonce, *, payer="0x" + "aa" * 20, amount="500000"):
    """A settled UCP receipt paid with a signed x402 authorization: it names the authorization, not a transaction."""
    return {
        "receiptId": "rcpt_ucp",
        "outcome": {"status": "settled"},
        "railReference": "ord_1",
        "offer": {"amount": {"amount": "0.5", "currency": "USD"}, "rail": "ucp", "offerRef": "chk_1"},
        "timestamps": {"createdAt": "2026-11-08T10:00:00.000Z", "railSubmittedAt": "2026-11-08T10:00:00.000Z"},
        "railDetail": {
            "rail": "ucp",
            "x402Network": NET,
            "x402Asset": USDC,
            "x402Payer": payer,
            "x402PayTo": PAYTO,
            "x402AmountAtomic": amount,
            "x402Nonce": nonce,
            "x402ValidBefore": 1999999999,
        },
    }


def test_a_ucp_crypto_receipt_is_found_by_its_nonce_and_confirmed():
    chain = Chain()
    try:
        nonce, payer = "0x" + "cc" * 32, "0x" + "aa" * 20
        paid_at = datetime.datetime(2026, 11, 8, 10, 0, tzinfo=datetime.UTC).timestamp()
        chain.t0 = int(paid_at) - 1000  # the payment falls around block 500
        tx = "0x" + "77" * 32
        chain.used[nonce[2:]] = True
        chain.events.append({"block": 520, "nonce": nonce, "transactionHash": tx})
        chain.moved(tx, frm=payer, amount=500000)
        rep = check_on_chain([ucp_crypto_receipt(nonce)], rpc={NET: chain.url})
        assert rep.ok and rep.confirmed == ["rcpt_ucp"], rep

        rep = check_on_chain([ucp_crypto_receipt(nonce, amount="900000")], rpc={NET: chain.url})
        assert not rep.ok and "didn't move 900000" in rep.mismatched[0][1]  # found, but not what it claims

        unused = "0x" + "dd" * 32
        rep = check_on_chain([ucp_crypto_receipt(unused)], rpc={NET: chain.url})
        assert not rep.ok and "hasn't been used on-chain" in rep.mismatched[0][1]  # "settled", yet never spent
        lapsed = ucp_crypto_receipt(unused)
        lapsed["railDetail"]["x402ValidBefore"] = int(paid_at)  # long past, by the chain's clock: it never will be
        rep = check_on_chain([lapsed], rpc={NET: chain.url})
        assert not rep.ok and "expired unused" in rep.mismatched[0][1]
    finally:
        chain.close()


@needs("ucp_sdk")
def test_a_ucp_checkout_paid_with_a_permit2_credential_is_found_and_confirmed():
    """A Permit2 credential (Mezo's x402 signs one) names its payer, amount and nonce on the receipt, and the
    chain is asked by Permit2's nonce."""
    import httpx
    from support.evm_node import SETTLE_TX, EvmNode
    from support.ucp_business import BASE, UCP_AGENT, Business, http_server
    from x402.http.utils import encode_payment_signature_header
    from x402.schemas import PaymentRequired, PaymentRequirements, ResourceInfo

    from linkhash.provo.rails import ucp

    network, token, amount = "eip155:31611", "0x" + "dd" * 20, 899 * 10**15
    account = Account.create()
    client = x402ClientSync()
    register_exact_evm_client(client, EthAccountSigner(account))
    client.set_spend_controls(
        {"allowed_assets": [{"network": network, "asset": token, "max_amount_per_payment": str(amount)}]}
    )
    extra = {"name": "PTUSD", "version": "1", "assetTransferMethod": "permit2"}
    asked = PaymentRequirements(
        scheme="exact",
        network=network,
        asset=token,
        amount=str(amount),
        pay_to=PAYTO,
        max_timeout_seconds=300,
        extra=extra,
    )
    signed = client.create_payment_payload(
        PaymentRequired(resource=ResourceInfo(url=f"{BASE}/checkout-sessions/chk_1"), accepts=[asked])
    )
    credential = {"type": "x402_payment", "token": encode_payment_signature_header(signed)}
    url, server = http_server(Business())
    http = httpx.Client(base_url=url, headers=UCP_AGENT)
    shop = ucp.attach(LocalSigner(SEED), http, policy=NO_POLICY)
    c = shop.post("/checkout-sessions", json={}).json()
    pick = {"id": "i1", "handler_id": "crypto", "type": "crypto", "selected": True, "credential": credential}
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        shop.post(f"/checkout-sessions/{c['id']}/complete", json={"payment": {"instruments": [pick]}})
    assert p.receipt is not None
    r = p.receipt.to_dict()
    d, nonce = r["railDetail"], signed.payload["permit2Authorization"]["nonce"]
    assert d["x402TransferMethod"] == "permit2" and d["x402Payer"].lower() == account.address.lower()
    assert d["x402AmountAtomic"] == str(amount) and d["x402Nonce"] == str(nonce)
    assert d["x402PayTo"].lower() == PAYTO.lower()

    moved = {
        "address": token,
        "topics": [TRANSFER, word(account.address), word(PAYTO)],
        "data": hex(amount),
        "transactionHash": SETTLE_TX,
    }
    node = EvmNode(
        {
            "eth_call": "0x" + "f" * 64,  # Permit2's nonceBitmap: the nonce is used
            "eth_getLogs": [moved],
            "eth_getTransactionByHash": {"input": "0x" + hex(int(nonce))[2:].rjust(64, "0")},
            "eth_getTransactionReceipt": {"status": "0x1", "logs": [moved]},
        }
    )
    try:
        rep = check_on_chain([r], rpc={network: node.url}, scan_wallets=False)
    finally:
        node.close()
        stop(server)
    assert rep.ok and rep.confirmed == [r["receiptId"]], rep


class Http(Served):
    """A stand-in endpoint: POST answers JSON-RPC from `rpc` (method -> fn(params));
    GET answers `get` (path -> fn(query))."""

    def __init__(self, rpc=None, get=None):
        from urllib.parse import parse_qs, urlparse

        self.rpc, self.get = rpc or {}, get or {}
        node = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def _send(self, obj):
                body = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fn = node.rpc.get(req["method"])
                self._send({"jsonrpc": "2.0", "id": req["id"], "result": fn(req["params"]) if fn else None})

            def do_GET(self):
                u = urlparse(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                fn = next((f for p, f in node.get.items() if u.path.endswith(p)), None)
                self._send(fn(q) if fn else {})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()


SOL = "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1"
MINT, PAYER_SOL, PAYEE_SOL = "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU", "Payer111", "Payee111"


def x402_receipt(network, tx, *, token, payer, payee, amount="10000"):
    return {
        "receiptId": "rcpt_" + network.split(":")[0],
        "outcome": {"status": "settled"},
        "railReference": tx,
        "railDetail": {
            "rail": "x402",
            "network": network,
            "asset": token,
            "payTo": payee,
            "payer": payer,
            "amountAtomic": amount,
        },
    }


def test_solana_balances_must_move_payer_to_payee():
    def get_transaction(params):
        if params[0] != "sig1":
            return None
        bal = lambda owner, amt: {"owner": owner, "mint": MINT, "uiTokenAmount": {"amount": str(amt)}}  # noqa: E731
        return {
            "meta": {
                "err": None,
                "preTokenBalances": [bal(PAYER_SOL, 50000), bal(PAYEE_SOL, 0)],
                "postTokenBalances": [bal(PAYER_SOL, 40000), bal(PAYEE_SOL, 10000)],
            }
        }

    node = Http(rpc={"getTransaction": get_transaction})
    try:
        ok = x402_receipt(SOL, "sig1", token=MINT, payer=PAYER_SOL, payee=PAYEE_SOL)
        assert check_on_chain([ok], rpc={SOL: node.url}).confirmed == ["rcpt_solana"]
        for change, why in (
            ({"amountAtomic": "20000"}, "didn't move 20000"),
            ({"payTo": "Someone1"}, "didn't move 10000"),
            ({"payer": "Someone1"}, "didn't move 10000"),
            ({"asset": "OtherMint"}, "moved none of token"),
        ):
            bad = {**ok, "railDetail": {**ok["railDetail"], **change}}
            assert why in check_on_chain([bad], rpc={SOL: node.url}).mismatched[0][1]
        missing = {**ok, "railReference": "sig2"}
        assert "no transaction" in check_on_chain([missing], rpc={SOL: node.url}).mismatched[0][1]
    finally:
        node.close()


TON, JETTON = "tvm:-3", "0:4aeb67010dc6a89aef91d7d9089abf0aa9d9703c911fa6ecf1830e86c9e7331e"
PAYER_TON, PAYEE_TON = "0:" + "bf" * 32, "0:" + "82" * 32


def test_ton_transfer_must_be_in_the_payers_trace():
    def transactions(q):
        if q.get("hash") != "aa" * 32:
            return {"transactions": []}
        return {
            "transactions": [
                {"account": PAYER_TON.upper(), "now": 1000, "trace_id": "T1", "description": {"aborted": False}}
            ]
        }

    def transfers(q):
        assert q["owner_address"] == PAYER_TON and q["jetton_master"] == JETTON and q["direction"] == "out"
        return {
            "jetton_transfers": [
                {"trace_id": "T0", "destination": PAYEE_TON.upper(), "amount": "10000"},  # another trace: not this
                {"trace_id": "T1", "destination": PAYEE_TON.upper(), "amount": "10000", "transaction_aborted": False},
            ]
        }

    node = Http(get={"/transactions": transactions, "/jetton/transfers": transfers})
    try:
        ok = x402_receipt(TON, "aa" * 32, token=JETTON, payer=PAYER_TON, payee=PAYEE_TON)
        assert check_on_chain([ok], rpc={TON: node.url}).confirmed == ["rcpt_tvm"]
        for change, why in (
            ({"amountAtomic": "20000"}, "didn't send 20000"),
            ({"payTo": "0:" + "11" * 32}, "didn't send 10000"),
            ({"payer": "0:" + "11" * 32}, "isn't the payer's"),
        ):
            bad = {**ok, "railDetail": {**ok["railDetail"], **change}}
            assert why in check_on_chain([bad], rpc={TON: node.url}).mismatched[0][1]
        missing = {**ok, "railReference": "bb" * 32}
        assert "no transaction" in check_on_chain([missing], rpc={TON: node.url}).mismatched[0][1]
    finally:
        node.close()


@pytest.mark.parametrize("later", [50, 300])
def test_a_ton_payment_is_found_however_many_the_wallet_sent_since(later):
    """Catches a true payment called a mismatch because the wallet's later transfers fill toncenter's first page: it
    lists the newest first, of those in the times asked for."""
    mine = {"trace_id": "T1", "destination": PAYEE_TON, "amount": "10000", "transaction_aborted": False}
    mine["transaction_now"] = 1005  # the transfer follows the payer's transaction by seconds
    sent = [{**mine, "trace_id": f"later{n}", "transaction_now": 1010} for n in range(later)] + [mine]

    def transfers(q):
        start, asked = int(q.get("offset", 0)), range(int(q["start_utime"]), int(q["end_utime"]) + 1)
        inside = [x for x in sent if x["transaction_now"] in asked]
        return {"jetton_transfers": inside[start : start + int(q["limit"])]}

    tx = {"account": PAYER_TON, "now": 1000, "trace_id": "T1", "description": {"aborted": False}}
    node = Http(get={"/transactions": lambda q: {"transactions": [tx]}, "/jetton/transfers": transfers})
    try:
        paid = x402_receipt(TON, "aa" * 32, token=JETTON, payer=PAYER_TON, payee=PAYEE_TON)
        report = OnChainChecks(rpc={TON: node.url}).check_chain([paid])
        assert report is None, report
    finally:
        node.close()


def test_a_ton_wallet_with_too_many_transfers_to_list_leaves_the_payment_unchecked():
    """A node whose list never ends. Catches a payment called a mismatch, or found, from a list read only in part."""
    other = {"trace_id": "T2", "destination": PAYEE_TON, "amount": "10000", "transaction_aborted": False}
    tx = {"account": PAYER_TON, "now": 1000, "trace_id": "T1", "description": {"aborted": False}}
    pages = {"/jetton/transfers": lambda q: {"jetton_transfers": [other] * int(q["limit"])}}
    node = Http(get={"/transactions": lambda q: {"transactions": [tx]}, **pages})
    try:
        paid = x402_receipt(TON, "aa" * 32, token=JETTON, payer=PAYER_TON, payee=PAYEE_TON)
        report = check_on_chain([paid], rpc={TON: node.url}, scan_wallets=False)
        assert report.unanswered == [paid["receiptId"]] and not report.mismatched
        assert "not all listed" in str(report.unchecked[0][1])
    finally:
        node.close()


def _at(receipt, iso="2026-11-08T10:00:00.000Z"):
    return {**receipt, "timestamps": {"createdAt": iso}}


def test_an_evm_wallets_transfer_no_receipt_names_is_flagged_not_failed():
    payer = "0x" + "aa" * 20
    paid_at = int(datetime.datetime(2026, 11, 8, 10, tzinfo=datetime.UTC).timestamp())
    t0 = paid_at - 1000  # block n at t0 + 2n: the receipt falls around block 500

    def log(tx, block):
        return {
            "transactionHash": tx,
            "blockNumber": hex(block),
            "address": USDC,
            "data": hex(10000),
            "topics": [TRANSFER, word(payer), word(PAYTO)],
        }

    known, other = "0x" + "11" * 32, "0x" + "22" * 32
    rpc = {
        "eth_getTransactionReceipt": lambda p: {"status": "0x1", "logs": [log(known, 500)]} if p[0] == known else None,
        "eth_blockNumber": lambda p: hex(2000),
        "eth_getBlockByNumber": lambda p: {"timestamp": hex(t0 + int(p[0], 16) * 2)},
        "eth_getLogs": lambda p: [
            e
            for e in (log(known, 500), log(other, 640))
            if int(p[0]["fromBlock"], 16) <= int(e["blockNumber"], 16) <= int(p[0]["toBlock"], 16)
        ],
    }
    node = Http(rpc=rpc)
    try:
        r = _at(x402_receipt(NET, known, token=USDC, payer=payer, payee=PAYTO))
        rep = check_on_chain([r], rpc={NET: node.url})
        assert rep.ok and rep.confirmed == ["rcpt_eip155"]  # flags don't fail it
        assert [u["tx"] for u in rep.unrecognized] == [other] and rep.unrecognized[0]["amount"] == "10000"
        assert check_on_chain([r], rpc={NET: node.url}, scan_wallets=False).unrecognized == []
    finally:
        node.close()


def test_a_channel_s_deposit_is_a_transfer_its_receipt_names():
    """Catches a deposit flagged as a transfer no receipt names: its receipt is escrowed, not settled."""
    payer, escrow = "0x" + "aa" * 20, "0x" + "ee" * 20
    paid_at = int(datetime.datetime(2026, 11, 8, 10, tzinfo=datetime.UTC).timestamp())
    t0 = paid_at - 1000
    settled, deposit = "0x" + "11" * 32, "0x" + "22" * 32

    def log(tx, to, block):
        return {
            "transactionHash": tx,
            "blockNumber": hex(block),
            "address": USDC,
            "data": hex(10000),
            "topics": [TRANSFER, word(payer), word(to)],
        }

    logs = [log(settled, PAYTO, 500), log(deposit, escrow, 510)]
    rpc = {
        "eth_getTransactionReceipt": lambda p: {
            "status": "0x1",
            "logs": [e for e in logs if e["transactionHash"] == p[0]],
        },
        "eth_blockNumber": lambda p: hex(2000),
        "eth_getBlockByNumber": lambda p: {"timestamp": hex(t0 + int(p[0], 16) * 2)},
        "eth_getLogs": lambda p: [
            e for e in logs if int(p[0]["fromBlock"], 16) <= int(e["blockNumber"], 16) <= int(p[0]["toBlock"], 16)
        ],
    }
    node = Http(rpc=rpc)
    try:
        bought = _at(x402_receipt(NET, settled, token=USDC, payer=payer, payee=PAYTO))
        opened = _at(x402_receipt(NET, deposit, token=USDC, payer=payer, payee=PAYTO))
        opened = {**opened, "receiptId": "rcpt_deposit", "outcome": {"status": "escrowed"}}
        assert check_on_chain([bought, opened], rpc={NET: node.url}).unrecognized == []
        for status in ("failed", "cancelled", "policy_blocked"):  # says nothing moved, and the chain says it did
            denied = {**opened, "outcome": {"status": status}}
            report = check_on_chain([bought, denied], rpc={NET: node.url})
            assert [u["tx"] for u in report.unrecognized] == [deposit], status
        alone = check_on_chain([bought], rpc={NET: node.url})
        assert [u["tx"] for u in alone.unrecognized] == [deposit]  # its receipt left out: flagged
        # an open payment, with no settled one beside it: its money moved, which its receipt can't say. Catches the
        # silence that reads as "it didn't move", and a second payment
        lost = {**bought, "railReference": None, "outcome": {"status": "settlement_unknown"}}
        assert [u["tx"] for u in check_on_chain([lost], rpc={NET: node.url}).unrecognized] == [settled, deposit]
        assert check_on_chain([lost], rpc={}).unrecognized == []
    finally:
        node.close()


def test_a_solana_wallets_transfer_no_receipt_names_is_flagged():
    def tx(payer_delta):
        bal = lambda owner, amt: {"owner": owner, "mint": MINT, "uiTokenAmount": {"amount": str(amt)}}  # noqa: E731
        return {
            "meta": {
                "err": None,
                "preTokenBalances": [bal(PAYER_SOL, 50000), bal(PAYEE_SOL, 0)],
                "postTokenBalances": [bal(PAYER_SOL, 50000 + payer_delta), bal(PAYEE_SOL, -payer_delta)],
            }
        }

    at = int(datetime.datetime(2026, 11, 8, 10, tzinfo=datetime.UTC).timestamp())
    sigs = [
        {"signature": "sig2", "blockTime": at + 60, "err": None},
        {"signature": "sig1", "blockTime": at, "err": None},
        {"signature": "old", "blockTime": at - 3600, "err": None},
    ]
    node = Http(rpc={"getTransaction": lambda p: tx(-10000), "getSignaturesForAddress": lambda p: sigs})
    try:
        r = _at(x402_receipt(SOL, "sig1", token=MINT, payer=PAYER_SOL, payee=PAYEE_SOL))
        rep = check_on_chain([r], rpc={SOL: node.url})
        assert rep.ok and [u["tx"] for u in rep.unrecognized] == ["sig2"]  # "old" is before the span
    finally:
        node.close()


def test_a_ton_wallets_transfer_no_receipt_names_is_flagged():
    def transactions(q):
        return {
            "transactions": [{"account": PAYER_TON, "now": 1000, "trace_id": "T1", "description": {"aborted": False}}]
        }

    def transfers(q):
        return {
            "jetton_transfers": [
                {"trace_id": "T1", "transaction_hash": "j1", "destination": PAYEE_TON, "amount": "10000"},
                {"trace_id": "T2", "transaction_hash": "j2", "destination": PAYEE_TON, "amount": "70000"},
            ]
        }

    node = Http(get={"/transactions": transactions, "/jetton/transfers": transfers})
    try:
        r = _at(x402_receipt(TON, "aa" * 32, token=JETTON, payer=PAYER_TON, payee=PAYEE_TON))
        rep = check_on_chain([r], rpc={TON: node.url})
        assert rep.ok and [(u["tx"], u["amount"]) for u in rep.unrecognized] == [("j2", "70000")]
    finally:
        node.close()


def upto_receipt(settled: str, tx="0x" + "77" * 32, payer="0x" + "aa" * 20):
    """An upto receipt: 0.01 USDC signed (10000 atomic), `settled` of it settled."""
    r = x402_receipt(NET, tx, token=USDC, payer=payer, payee=PAYTO, amount="10000")
    r["railDetail"]["scheme"] = "upto"
    r["offer"] = {"amount": {"amount": "0.01", "currency": "USDC"}, "rail": "x402"}
    r["amountSettled"] = {"amount": settled, "currency": "USDC"}
    return r


def test_an_upto_receipt_is_checked_against_what_settled_not_the_signed_most(node):
    payer, tx = "0x" + "aa" * 20, "0x" + "77" * 32
    node.moved(tx, frm=payer, amount=4000)  # 0.004 USDC moved
    assert check_on_chain([upto_receipt("0.004")], rpc={NET: node.url}, scan_wallets=False).ok
    node.moved(tx, frm=payer, amount=10000)  # all 0.01 moved, but the receipt says 0.004
    rep = check_on_chain([upto_receipt("0.004")], rpc={NET: node.url}, scan_wallets=False)
    assert not rep.ok and "didn't move 4000" in rep.mismatched[0][1]
    rep = check_on_chain([upto_receipt("0.0000005")], rpc={NET: node.url}, scan_wallets=False)
    assert not rep.ok and "whole number" in rep.mismatched[0][1]


def test_a_duplicate_key_is_unreadable_not_checked(node):
    payer = "0x" + "aa" * 20
    node.moved(TX, frm=payer)
    good = json.dumps(x402_receipt(NET, TX, token=USDC, payer=payer, payee=PAYTO))
    twice = good[:-1] + ', "railReference": "0x' + "99" * 32 + '"}'  # a second value for a signed field
    rep = check_on_chain([twice], rpc={NET: node.url}, scan_wallets=False)
    assert rep.confirmed == [] and "duplicate key" in rep.unchecked[0][1]


def test_the_ton_scan_reads_every_page():
    """Catches the wallet scan stopping after its first page of toncenter's transfers."""
    pages = []
    rows = [
        {"trace_id": f"T{i}", "transaction_hash": f"j{i}", "destination": PAYEE_TON, "amount": "1"} for i in range(301)
    ]

    def transfers(q):
        start = int(q.get("offset", 0))
        pages.append((start, int(q["limit"])))
        return {"jetton_transfers": rows[start : start + int(q["limit"])]}

    def transactions(q):
        return {
            "transactions": [{"account": PAYER_TON, "now": 1000, "trace_id": "T0", "description": {"aborted": False}}]
        }

    node = Http(get={"/transactions": transactions, "/jetton/transfers": transfers})
    try:
        r = _at(x402_receipt(TON, "aa" * 32, token=JETTON, payer=PAYER_TON, payee=PAYEE_TON, amount="1"))
        rep = check_on_chain([r], rpc={TON: node.url})
        assert len(rep.unrecognized) == 300  # all but the receipt's own
        assert len(pages) > 1 and pages[0][1] < 301  # past one page, as the scan asked for them
    finally:
        node.close()


def test_the_solana_scan_goes_on_past_a_signature_with_no_block_time():
    at = int(datetime.datetime(2026, 11, 8, 10, tzinfo=datetime.UTC).timestamp())
    sigs = [
        {"signature": "new", "blockTime": None, "err": None},  # too new to have its time yet
        {"signature": "sig2", "blockTime": at + 60, "err": None},
        {"signature": "sig1", "blockTime": at, "err": None},
    ]

    def tx(p):
        bal = lambda owner, amt: {"owner": owner, "mint": MINT, "uiTokenAmount": {"amount": str(amt)}}  # noqa: E731
        moved = {"preTokenBalances": [bal(PAYER_SOL, 50000), bal(PAYEE_SOL, 0)]}
        moved["postTokenBalances"] = [bal(PAYER_SOL, 40000), bal(PAYEE_SOL, 10000)]
        return {"meta": {"err": None, **moved}}

    node = Http(rpc={"getTransaction": tx, "getSignaturesForAddress": lambda p: sigs})
    try:
        r = _at(x402_receipt(SOL, "sig1", token=MINT, payer=PAYER_SOL, payee=PAYEE_SOL))
        rep = check_on_chain([r], rpc={SOL: node.url})
        assert sorted(u["tx"] for u in rep.unrecognized) == ["new", "sig2"]
    finally:
        node.close()


def test_a_receipt_that_couldn_t_be_checked_isn_t_flagged_as_a_stranger():
    """Two receipts from one wallet: the node answers for the first's transaction, not the second's, and
    lists the wallet's transfers. The second's own transfer isn't one "no receipt names"."""
    payer, ok, failing = "0x" + "aa" * 20, "0x" + "11" * 32, "0x" + "33" * 32
    paid_at = int(datetime.datetime(2026, 11, 8, 10, tzinfo=datetime.UTC).timestamp())
    t0 = paid_at - 1000

    def log(tx, block):
        return {
            "transactionHash": tx,
            "blockNumber": hex(block),
            "address": USDC,
            "data": hex(10000),
            "topics": [TRANSFER, word(payer), word(PAYTO)],
        }

    def receipt_of(p):
        if p[0] == failing:
            raise RuntimeError("the node fails this one call")
        return {"status": "0x1", "logs": [log(ok, 500)]}

    logs = (log(ok, 500), log(failing, 520))
    rpc = {
        "eth_getTransactionReceipt": receipt_of,
        "eth_blockNumber": lambda p: hex(2000),
        "eth_getBlockByNumber": lambda p: {"timestamp": hex(t0 + int(p[0], 16) * 2)},
        "eth_getLogs": lambda p: [
            e for e in logs if int(p[0]["fromBlock"], 16) <= int(e["blockNumber"], 16) <= int(p[0]["toBlock"], 16)
        ],
    }
    node = Http(rpc=rpc)
    try:
        first = _at(x402_receipt(NET, ok, token=USDC, payer=payer, payee=PAYTO))
        second = {**_at(x402_receipt(NET, failing, token=USDC, payer=payer, payee=PAYTO)), "receiptId": "rcpt_2"}
        rep = check_on_chain([first, second], rpc={NET: node.url})
        assert rep.confirmed == ["rcpt_eip155"] and rep.unchecked and rep.unrecognized == [], rep
    finally:
        node.close()


@contextmanager
def a_wallet_s_node(moved, payer="0x" + "aa" * 20):
    """An EVM node where `payer` made one transfer of USDC for each of `moved` (transactions), when AT was."""
    at = int(datetime.datetime.fromisoformat(AT).timestamp())
    logs = [
        {
            "transactionHash": tx,
            "blockNumber": hex(500 + n),
            "address": USDC,
            "data": hex(10000),
            "topics": [TRANSFER, word(payer), word(PAYTO)],
        }
        for n, tx in enumerate(moved)
    ]
    node = Http(
        rpc={
            "eth_getTransactionReceipt": lambda p: {
                "status": "0x1",
                "logs": [e for e in logs if e["transactionHash"] == p[0]],
            },
            "eth_blockNumber": lambda p: hex(2000),
            "eth_getBlockByNumber": lambda p: {"timestamp": hex(at - 1000 + int(p[0], 16) * 2)},
            "eth_getLogs": lambda p: [
                e for e in logs if int(p[0]["fromBlock"], 16) <= int(e["blockNumber"], 16) <= int(p[0]["toBlock"], 16)
            ],
        }
    )
    try:
        yield node.url
    finally:
        node.close()


AT = "2026-11-08T10:00:00.000Z"
PAID_BY, FIRST, SECOND = "0x" + "aa" * 20, "0x" + "11" * 32, "0x" + "22" * 32


def test_a_refused_push_s_transfer_is_named_by_its_failed_receipt():
    """The one failed payment whose money moved: MPP's push, refused by the seller after the transfer."""
    paid = _at(x402_receipt(NET, FIRST, token=USDC, payer=PAID_BY, payee=PAYTO))
    detail = {**paid["railDetail"], "rail": "mpp", "mode": "push", "txHash": SECOND, "currency": USDC, "chainId": 1}
    refused = {**paid, "receiptId": "push", "railReference": None, "railDetail": detail, "offer": {"network": NET}}
    refused["outcome"] = {"status": "failed", "error": {"code": "credential_invalid"}}
    with a_wallet_s_node([FIRST, SECOND]) as url:
        assert check_on_chain([paid, refused], rpc={NET: url}).unrecognized == []


def test_one_wallet_written_two_ways_is_listed_once():
    """Catches a settled transfer flagged, and a stray one flagged twice, when two sellers write the token's or the
    payer's address in different letter case."""
    paid = _at(x402_receipt(NET, FIRST, token=USDC, payer=PAID_BY, payee=PAYTO))
    detail = {**paid["railDetail"], "asset": USDC.lower(), "payer": "0x" + "AA" * 20}
    lost = {**paid, "receiptId": "lost", "railReference": None, "railDetail": detail}
    lost["outcome"] = {"status": "settlement_unknown"}
    assert USDC.lower() != USDC
    with a_wallet_s_node([FIRST, SECOND]) as url:
        assert [u["tx"] for u in check_on_chain([paid, lost], rpc={NET: url}).unrecognized] == [SECOND]


def test_an_open_ton_receipt_s_transaction_is_known_by_its_trace():
    tx = {"account": PAYER_TON, "now": 1000, "trace_id": "T1", "description": {"aborted": False}}
    moved = {"trace_id": "T1", "transaction_hash": "jetton-wallet-s", "destination": PAYEE_TON, "amount": "10000"}
    node = Http(
        get={
            "/transactions": lambda q: {"transactions": [tx]},
            "/jetton/transfers": lambda q: {"jetton_transfers": [moved]},
        }
    )
    try:
        for status in ("pending", "settlement_unknown"):
            open_one = _at(x402_receipt(TON, "aa" * 32, token=JETTON, payer=PAYER_TON, payee=PAYEE_TON))
            open_one["outcome"] = {"status": status}
            assert check_on_chain([open_one], rpc={TON: node.url}).unrecognized == []
    finally:
        node.close()


def test_an_open_payment_whose_node_doesn_t_answer_is_unanswered():
    """Its wallet's list is all there is to check of it. Catches `provo verify` exiting 0 with nothing checked."""
    lost = _at(x402_receipt(NET, None, token=USDC, payer=PAID_BY, payee=PAYTO))
    lost["outcome"] = {"status": "settlement_unknown"}
    report = check_on_chain([lost], rpc={NET: "http://127.0.0.1:9"})
    assert report.unanswered == ["rcpt_eip155"] and len(report.unscanned) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"outcome": {"status": ["settled"]}},
        {"railDetail": {"rail": "x402", "network": NET, "asset": USDC, "payer": ["a"]}},
        {"railDetail": {"rail": "x402", "network": NET, "asset": ["a"], "payer": PAID_BY}},
        {"timestamps": {"createdAt": "yesterday"}},
    ],
)
def test_a_malformed_open_receipt_doesn_t_stop_the_check(change):
    open_one = _at(x402_receipt(NET, None, token=USDC, payer=PAID_BY, payee=PAYTO))
    open_one["outcome"] = {"status": "pending"}
    paid = _at(x402_receipt(NET, FIRST, token=USDC, payer=PAID_BY, payee=PAYTO))
    with a_wallet_s_node([FIRST]) as url:
        assert check_on_chain([{**open_one, **change}, paid], rpc={NET: url}).confirmed == ["rcpt_eip155"]


def test_a_payment_already_resolved_is_not_unanswered():
    """The open receipt's transfer is its resolution's, which the node confirms; only the wallet's list fails."""
    paid = _at(x402_receipt(NET, FIRST, token=USDC, payer=PAID_BY, payee=PAYTO))
    paid["railDetail"]["resolvesReceiptId"] = "lost"
    lost = {**paid, "receiptId": "lost", "railReference": None, "outcome": {"status": "settlement_unknown"}}
    lost["railDetail"] = {k: v for k, v in paid["railDetail"].items() if k != "resolvesReceiptId"}
    topics = [TRANSFER, word(PAID_BY), word(PAYTO)]
    moved = {"transactionHash": FIRST, "address": USDC, "data": hex(10000), "topics": topics}
    node = Http(rpc={"eth_getTransactionReceipt": lambda p: {"status": "0x1", "logs": [moved]}})
    try:
        report = check_on_chain([lost, paid], rpc={NET: node.url})
    finally:
        node.close()
    assert report.confirmed == ["rcpt_eip155"] and len(report.unscanned) == 1 and report.unanswered == []


def test_a_ton_payment_toncenter_refuses_to_look_up_is_unanswered():
    """Catches the connection of toncenter's refusal (429: over its limit) left open, which fails the test."""

    def over_its_limit(path, params):
        raise NodeRefuses(429)

    url, asked, server = toncenter(over_its_limit)
    try:
        receipt = x402_receipt(TON, "aa" * 32, token=JETTON, payer=PAYER_TON, payee=PAYEE_TON)
        report = check_on_chain([receipt], rpc={TON: url}, scan_wallets=False)
        gc.collect()
    finally:
        stop(server)
    assert asked and report.unanswered == ["rcpt_tvm"] and report.confirmed == []


def test_an_open_ton_receipt_whose_trace_can_t_be_read_is_unanswered():
    """Its own transfer can't be told from another. Catches it listed as one no receipt names."""
    moved = {"trace_id": "T1", "transaction_hash": "jetton-wallet-s", "destination": PAYEE_TON, "amount": "10000"}
    node = Http(get={"/transactions": lambda q: 1 / 0, "/jetton/transfers": lambda q: {"jetton_transfers": [moved]}})
    open_one = _at(x402_receipt(TON, "aa" * 32, token=JETTON, payer=PAYER_TON, payee=PAYEE_TON))
    open_one["outcome"] = {"status": "pending"}
    try:
        report = check_on_chain([open_one], rpc={TON: node.url})
    finally:
        node.close()
    assert report.unanswered == ["rcpt_tvm"] and report.unrecognized == []


def test_a_malformed_settled_receipt_doesn_t_stop_the_check():
    paid = _at(x402_receipt(NET, FIRST, token=USDC, payer=PAID_BY, payee=PAYTO))
    bad = {**paid, "receiptId": "bad", "railDetail": {**paid["railDetail"], "payer": ["a"]}}
    with a_wallet_s_node([FIRST]) as url:
        report = check_on_chain([bad, paid], rpc={NET: url})
    assert report.confirmed == ["rcpt_eip155"] and [rid for rid, _ in report.unchecked] == ["bad"]


@pytest.mark.parametrize("status", ["settled", "pending"])
@pytest.mark.parametrize(
    "where, said",
    [
        (("railReference",), ["a"]),
        (("railReference",), {"a": 1}),
        (("railDetail", "payTo"), ["a"]),
        (("railDetail", "payTo"), 5),
        (("railDetail", "amountAtomic"), "x"),
        (("railDetail", "amountAtomic"), ["a"]),
        (("amountSettled", "amount"), "1e999999999"),
    ],
)
def test_no_malformed_receipt_stops_the_check(where, said, status):
    paid = _at(x402_receipt(NET, FIRST, token=USDC, payer=PAID_BY, payee=PAYTO))
    bad = {**json.loads(json.dumps(paid)), "receiptId": "bad", "outcome": {"status": status}}
    holder = bad if len(where) == 1 else bad.setdefault(where[0], {})
    holder[where[-1]] = said
    bad["offer"] = {"amount": {"amount": "0.01", "currency": "USDC"}}
    with a_wallet_s_node([FIRST]) as url:
        report = check_on_chain([bad, paid], rpc={NET: url})
    assert report.confirmed == ["rcpt_eip155"]
    if status == "settled":
        assert "bad" in [rid for rid, _ in [*report.unchecked, *report.mismatched]]


@pytest.mark.parametrize("item", [5, [1]])
def test_an_item_that_isn_t_a_receipt_is_unchecked(item):
    assert len(check_on_chain([item], rpc={}).unchecked) == 1


def test_an_open_payment_no_receipt_of_its_rail_resolves_stays_unanswered():
    """Catches a node that didn't answer hidden by an unrelated receipt, or by an open receipt with no id."""
    lost = _at(x402_receipt(NET, FIRST, token=USDC, payer=PAID_BY, payee=PAYTO))
    lost.update(receiptId="lost", outcome={"status": "settlement_unknown"})
    other = {"receiptId": "o", "outcome": {"status": "failed"}}
    other["railDetail"] = {"rail": "acp", "resolvesReceiptId": "lost"}
    nameless = {**lost, "receiptId": None}
    node = Http()
    try:
        report = check_on_chain([lost, other, nameless], rpc={NET: node.url})
    finally:
        node.close()
    assert report.unanswered == ["lost", "None"]


@pytest.mark.parametrize("known", [[], [{"hash": "x"}]])
def test_an_open_ton_receipt_toncenter_doesn_t_know_yet_is_unanswered(known):
    moved = {"trace_id": "T1", "transaction_hash": "jetton-wallet-s", "destination": PAYEE_TON, "amount": "10000"}
    get = {
        "/transactions": lambda q: {"transactions": known},
        "/jetton/transfers": lambda q: {"jetton_transfers": [moved]},
    }
    node = Http(get=get)
    open_one = _at(x402_receipt(TON, "aa" * 32, token=JETTON, payer=PAYER_TON, payee=PAYEE_TON))
    open_one["outcome"] = {"status": "pending"}
    try:
        report = check_on_chain([open_one], rpc={TON: node.url})
    finally:
        node.close()
    assert report.unanswered == ["rcpt_tvm"] and report.unrecognized == []


@pytest.mark.parametrize(
    "said",
    [
        {"x402Nonce": "0xzz"},
        {"x402Payer": "x"},
        {"x402Asset": "x"},
        {"x402Payer": None},
        {"x402AmountAtomic": "9" * 5000},
    ],
)
def test_no_malformed_ucp_receipt_stops_the_check(said):
    detail = {"rail": "ucp", "x402Network": NET, "x402Asset": USDC, "x402PayTo": PAYTO, "x402Payer": PAID_BY}
    detail.update(x402AmountAtomic="10000", x402Nonce="0x" + "11" * 32, x402ValidBefore="1790000000")
    bad = _at({"receiptId": "bad", "outcome": {"status": "settled"}, "railDetail": {**detail, **said}})
    paid = _at(x402_receipt(NET, FIRST, token=USDC, payer=PAID_BY, payee=PAYTO))
    with a_wallet_s_node([FIRST]) as url:
        report = check_on_chain([bad, paid], rpc={NET: url})
    assert report.confirmed == ["rcpt_eip155"]
    assert "bad" in [rid for rid, _ in [*report.unchecked, *report.mismatched]]


def test_a_settled_receipt_that_can_t_be_checked_still_names_its_transaction():
    paid = _at(x402_receipt(NET, FIRST, token=USDC, payer=PAID_BY, payee=PAYTO))
    other = _at(x402_receipt(NET, "0x" + "cd" * 32, token=USDC, payer=PAID_BY, payee=PAYTO))
    other.update(receiptId="other")
    other["railDetail"]["payTo"] = ["a"]
    with a_wallet_s_node([FIRST, "0x" + "cd" * 32]) as url:
        report = check_on_chain([paid, other], rpc={NET: url})
    assert report.unrecognized == [] and [rid for rid, _ in report.unchecked] == ["other"]


@pytest.mark.parametrize("resolves", [None, "lost"])
def test_a_ton_payment_whose_trace_can_t_be_read_isn_t_listed_as_unrecognized(resolves):
    moved = {"trace_id": "T1", "transaction_hash": "jetton-wallet-s", "destination": PAYEE_TON, "amount": "10000"}
    node = Http(get={"/transactions": lambda q: 1 / 0, "/jetton/transfers": lambda q: {"jetton_transfers": [moved]}})
    paid = _at(x402_receipt(TON, "aa" * 32, token=JETTON, payer=PAYER_TON, payee=PAYEE_TON))
    lost = {**json.loads(json.dumps(paid)), "receiptId": "lost", "outcome": {"status": "settlement_unknown"}}
    paid["railDetail"]["resolvesReceiptId"] = resolves
    try:
        report = check_on_chain([lost, paid] if resolves else [paid], rpc={TON: node.url})
    finally:
        node.close()
    assert report.unrecognized == [] and len(report.unscanned) == 1 and report.unanswered == ["rcpt_tvm"]


UCP_PAID = {
    "rail": "ucp",
    "x402Network": NET,
    "x402Asset": USDC,
    "x402PayTo": PAYTO,
    "x402Payer": PAID_BY,
    "x402AmountAtomic": "10000",
    "x402Nonce": "0x" + "11" * 32,
    "x402ValidBefore": "1790000000",
}


def _ucp(**said):
    return _at({"receiptId": "ucp", "outcome": {"status": "settled"}, "railDetail": {**UCP_PAID, **said}})


@pytest.mark.parametrize("answer", [5, [1], {"status": "0x1", "logs": [5]}])
def test_a_node_that_answers_nonsense_is_unanswered_not_the_receipt_s_fault(answer):
    paid = _at(x402_receipt(NET, FIRST, token=USDC, payer=PAID_BY, payee=PAYTO))
    node = Http(rpc={"eth_getTransactionReceipt": lambda p: answer})
    try:
        report = check_on_chain([paid], rpc={NET: node.url}, scan_wallets=False)
    finally:
        node.close()
    assert report.unanswered == ["rcpt_eip155"] and "malformed" not in report.unchecked[0][1]


@pytest.mark.parametrize("status", ["settled", "settlement_unknown"])
@pytest.mark.parametrize("answer", [{"transactions": [5]}, {"transactions": [{"account": PAYER_TON, "now": "soon"}]}])
def test_a_toncenter_that_answers_nonsense_is_unanswered(answer, status):
    moved = {"trace_id": "T1", "transaction_hash": "jw", "destination": PAYEE_TON, "amount": "10000"}
    node = Http(get={"/transactions": lambda q: answer, "/jetton/transfers": lambda q: {"jetton_transfers": [moved]}})
    r = _at(x402_receipt(TON, "aa" * 32, token=JETTON, payer=PAYER_TON, payee=PAYEE_TON))
    r["outcome"]["status"] = status
    try:
        report = check_on_chain([r], rpc={TON: node.url})
    finally:
        node.close()
    assert set(report.unanswered) == {"rcpt_tvm"} and report.unrecognized == [] and len(report.unscanned) == 1


def test_a_wallet_list_that_is_nonsense_is_unscanned():
    node = Http(get={"/transactions": lambda q: 1 / 0, "/jetton/transfers": lambda q: {"jetton_transfers": [5]}})
    r = _at(x402_receipt(TON, None, token=JETTON, payer=PAYER_TON, payee=PAYEE_TON))
    r["outcome"]["status"] = "settlement_unknown"
    try:
        report = check_on_chain([r], rpc={TON: node.url})
    finally:
        node.close()
    assert len(report.unscanned) == 1 and report.unanswered == ["rcpt_tvm"]


def test_a_ucp_payment_whose_search_failed_isn_t_listed_as_unrecognized():
    """The node fails the search by nonce, but lists the wallet's transfers, this payment's among them."""
    with a_wallet_s_node([FIRST]) as url:
        report = check_on_chain([_ucp()], rpc={NET: url})
    assert report.unrecognized == [] and len(report.unscanned) == 1 and set(report.unanswered) == {"ucp"}


def test_a_progress_callback_s_error_reaches_the_caller():
    steps = []

    def broken(step):  # fails once
        steps.append(step)
        if len(steps) == 1:
            raise RuntimeError("the caller's own")

    r = _at(x402_receipt(NET, FIRST, token=USDC, payer=PAID_BY, payee=PAYTO))
    with a_wallet_s_node([FIRST]) as url, pytest.raises(RuntimeError, match="the caller's own"):
        check_on_chain([r], rpc={NET: url}, progress=broken)


@pytest.mark.parametrize("status", ["settled", "escrowed"])
def test_a_settled_amount_too_long_to_write_doesn_t_stop_the_check(status):
    r = _at(x402_receipt(NET, FIRST, token=USDC, payer=PAID_BY, payee=PAYTO))
    r["outcome"]["status"] = status
    r.update(offer={"amount": {"amount": "0.01"}}, amountSettled={"amount": "9" * 5000})
    with a_wallet_s_node([FIRST]) as url:
        report = check_on_chain([r], rpc={NET: url})
    assert report.confirmed == [] and report.unrecognized == []


@pytest.mark.parametrize("where", ["amountAtomic", "amountSettled"])
@pytest.mark.parametrize("digits", [79, 5000])
def test_an_amount_no_token_has_is_a_mismatch(where, digits):
    """The transaction moved another amount. Catches a forged receipt passed as one that names no transfer."""
    r = _at(x402_receipt(NET, FIRST, token=USDC, payer=PAID_BY, payee=PAYTO))
    if where == "amountAtomic":
        r["railDetail"]["amountAtomic"] = "1" + "0" * digits
    else:
        r.update(offer={"amount": {"amount": "0.01"}}, amountSettled={"amount": "9" * digits})
    with a_wallet_s_node([FIRST]) as url:
        report = check_on_chain([r], rpc={NET: url})
    assert [rid for rid, _ in report.mismatched] == ["rcpt_eip155"]


@pytest.mark.parametrize("trace", [["T1"], {"a": 1}])
def test_a_toncenter_s_odd_trace_is_unanswered(trace):
    moved = {"trace_id": trace, "transaction_hash": "jw", "destination": PAYEE_TON, "amount": "10000"}
    sent = {"account": PAYER_TON, "now": 1000, "trace_id": trace}
    node = Http(
        get={
            "/transactions": lambda q: {"transactions": [sent]},
            "/jetton/transfers": lambda q: {"jetton_transfers": [moved]},
        }
    )
    r = _at(x402_receipt(TON, "aa" * 32, token=JETTON, payer=PAYER_TON, payee=PAYEE_TON))
    try:
        report = check_on_chain([r], rpc={TON: node.url})
    finally:
        node.close()
    assert set(report.unanswered) == {"rcpt_tvm"} and len(report.unscanned) == 1 and report.unrecognized == []


@pytest.mark.parametrize("status", ["settled", "settlement_unknown"])
def test_a_number_too_long_to_write_doesn_t_stop_the_check(status):
    """Only a dict can hold one: the JSON reader refuses it."""
    paid = _at(x402_receipt(NET, FIRST, token=USDC, payer=PAID_BY, payee=PAYTO))
    bad = {**json.loads(json.dumps(paid)), "receiptId": "bad", "outcome": {"status": status}}
    bad["railDetail"]["amountAtomic"] = 10**5000
    with a_wallet_s_node([FIRST]) as url:
        report = check_on_chain([bad, paid], rpc={NET: url})
    assert report.confirmed == ["rcpt_eip155"]


def test_a_permit2_nonce_in_hex_is_looked_for_as_its_number():
    """Another client may write the number in hex. Catches a payment called unchecked, its transfer a stranger's."""
    asked = []
    node = Http(rpc={"eth_blockNumber": lambda p: hex(1000), "eth_call": lambda p: asked.append(p[0]["data"]) or 1 / 0})
    try:
        for nonce in ("0x111", str(0x111)):
            report = check_on_chain([_ucp(x402TransferMethod="permit2", x402Nonce=nonce)], rpc={NET: node.url})
            assert set(report.unanswered) == {"ucp"} and report.unrecognized == []
    finally:
        node.close()
    assert asked and len(set(asked)) == 1  # one question to the chain, however the nonce is written


@pytest.mark.parametrize("said", [{"amountAtomic": "1" + "0" * 79}, {"amountAtomic": "1" + "0" * 5000}])
def test_a_mismatched_amount_s_own_transfer_isn_t_a_stranger_s(said):
    """TON knows a transfer by its trace, which isn't looked up once the amount is wrong."""
    moved = {"trace_id": "T1", "transaction_hash": "jw", "destination": PAYEE_TON, "amount": "10000"}
    node = Http(get={"/jetton/transfers": lambda q: {"jetton_transfers": [moved]}})
    r = _at(x402_receipt(TON, "aa" * 32, token=JETTON, payer=PAYER_TON, payee=PAYEE_TON))
    r["railDetail"].update(said)
    r.update(offer={"amount": {"amount": "0.01"}}, amountSettled={"amount": "0.01"})
    try:
        report = check_on_chain([r], rpc={TON: node.url})
    finally:
        node.close()
    assert [rid for rid, _ in report.mismatched] == ["rcpt_tvm"]
    assert report.unrecognized == [] and len(report.unscanned) == 1
