"""check_on_chain / OnChainChecks: a settled receipt's transaction, asked of the chain (a stand-in JSON-RPC
node here): it must have succeeded and moved the receipt's amount of its token from its payer to its payee."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytest.importorskip("x402", reason="install with: uv run --group x402 ...")

from eth_account import Account
from support.sdks import needs
from support.servers import Served, stop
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
    assert "not settled on an EVM chain" in check_on_chain([card], rpc={NET: node.url}).unchecked[0][1]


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
        {"receiptId": "rcpt_card", "result": "unchecked", "why": "card: not settled on an EVM chain"},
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
    import datetime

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


def _at(receipt, iso="2026-11-08T10:00:00.000Z"):
    return {**receipt, "timestamps": {"createdAt": iso}}


def test_an_evm_wallets_transfer_no_receipt_names_is_flagged_not_failed():
    import datetime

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

    import datetime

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
    import datetime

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
    import datetime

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
