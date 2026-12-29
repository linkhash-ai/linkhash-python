"""x402's batch settlement offline: a seller that speaks the batch-settlement scheme as the SDK's own server does,
and a stand-in EVM node it records the x402BatchSettlement contract's events on, for the SDK's own client
(BatchSettlementEvmScheme) to pay through and resolve_channel to read.

The seller's 402 names the channel's receiver and receiverAuthorizer. A deposit goes to the facilitator, which
moves it into escrow on-chain (Deposited) and answers with its transaction; a voucher is taken locally (no
transaction), as the SDK's server takes it. The receiver claims what it charged (Claimed) and refunds the rest
(Refunded) when the test says so. mode: ok | refuse (a fresh 402 after payment: nothing moved) | lost (the
deposit moved, but the answer is a 502) | pending (the deposit moved, but the answer is settlement_pending, naming
its transaction). hold: a threading.Barrier each paid request waits at before it's answered,
so payments at once are all in flight together."""

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from eth_abi.abi import encode  # where it's defined: the package doesn't re-export it
from x402.http.utils import (
    decode_payment_signature_header,
    encode_payment_required_header,
    encode_payment_response_header,
)
from x402.schemas import PaymentRequired, PaymentRequirements, ResourceInfo, SettleResponse

from support.channel_contracts import BATCH_EVENTS, BATCH_SCHEME, batch_contract, topic
from support.servers import Served

NET, CHAIN = "eip155:84532", 84532
USDC = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"  # Base Sepolia's, in the SDK's own token table
RECEIVER = "0x1111111111111111111111111111111111111111"
AUTHORIZER = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"  # the receiver's authorizer (signs claims, refunds)
KEY = "0x" + "4c" * 32  # the payer's EVM key (offline only)


class BatchNode(Served):
    """A stand-in EVM RPC: what resolve_channel asks (eth_blockNumber, eth_getTransactionReceipt, eth_getLogs),
    with the contract's events as the seller made them, a block each."""

    def __init__(self):
        self.block, self.logs, self.receipts, self.lock = 1000, [], {}, threading.Lock()
        self.no_latest_block = False  # a node that answers eth_blockNumber with null, as one behind may
        node = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_POST(self):
                ask = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                answer = node._answer(ask["method"], ask.get("params") or [])
                body = json.dumps({"jsonrpc": "2.0", "id": ask.get("id"), "result": answer}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def _answer(self, method, params):
        with self.lock:
            if method == "eth_blockNumber" and self.no_latest_block:
                return None
            if method == "eth_chainId":
                return hex(CHAIN)
            if method == "eth_blockNumber":
                return hex(self.block)
            if method == "eth_getTransactionReceipt":
                return self.receipts.get(str(params[0]).lower())
            if method == "eth_getLogs":
                q = params[0]
                lo, hi = int(q["fromBlock"], 16), int(q["toBlock"], 16)
                wanted, channel = [t.lower() for t in q["topics"][0]], q["topics"][1].lower()
                return [
                    x
                    for x in self.logs
                    if lo <= int(x["blockNumber"], 16) <= hi
                    and x["topics"][0] in wanted
                    and x["topics"][1] == channel
                    and x["address"].lower() in _addresses(q)
                ]
            return None

    def emit(self, name: str, channel: str, sender: str, *values: int) -> str:
        """Record one of the contract's events, in a block and a transaction of its own; its transaction hash."""
        return self.emit_together([(name, channel, sender, *values)])

    def emit_together(self, events: list[tuple]) -> str:
        """Record events (name, channel, sender, values...) in one transaction, in order; its hash."""
        with self.lock:
            self.block += 1
            tx = "0x" + f"{self.block:064x}"
            for i, (name, channel, sender, *values) in enumerate(events):
                signature, types, _ = BATCH_EVENTS[name]
                self.logs.append(
                    {
                        "address": batch_contract(),
                        "topics": [topic(signature), channel.lower(), "0x" + sender.lower()[2:].rjust(64, "0")],
                        "data": "0x" + encode(types, list(values)).hex(),
                        "blockNumber": hex(self.block),
                        "logIndex": hex(i),
                        "transactionHash": tx,
                    }
                )
            logs = [x for x in self.logs if x["transactionHash"] == tx]  # a node's receipt carries its logs
            self.receipts[tx] = {"transactionHash": tx, "blockNumber": hex(self.block), "status": "0x1", "logs": logs}
            return tx


class BatchSeller(Served):
    """The seller: price (atomic) per request, its channels' books, and the node it moves money on."""

    def __init__(self, node: BatchNode, price: str = "10000"):
        self.node, self.price, self.mode = node, price, "ok"
        self.receiver = RECEIVER  # whom its terms pay
        self.hold: threading.Barrier | None = None  # each paid request waits here, while the test holds it
        self.answers = 200  # the status of a paid answer
        self.terms: dict = {}  # added to its terms' extra
        self.says: dict | None = None  # members its settlement answer has instead
        self.channels: dict[str, dict] = {}  # channel id -> balance, charged, claimed
        s = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                s._serve(self)

            do_POST = do_GET

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/data"

    def _requirements(self) -> PaymentRequirements:
        return PaymentRequirements(
            scheme=BATCH_SCHEME,
            network=NET,
            asset=USDC,
            amount=self.price,
            pay_to=self.receiver,
            max_timeout_seconds=120,
            extra={"receiverAuthorizer": AUTHORIZER, "withdrawDelay": 900, "name": "USDC", "version": "2"} | self.terms,
        )

    def _ask(self, h, error=None):
        req = PaymentRequired(error=error, resource=ResourceInfo(url=self.url), accepts=[self._requirements()])
        h.send_response(402)
        h.send_header("PAYMENT-REQUIRED", encode_payment_required_header(req))
        h.end_headers()

    def _serve(self, h):
        sig = h.headers.get("PAYMENT-SIGNATURE")
        if not sig:
            return self._ask(h)
        payload = decode_payment_signature_header(sig)
        inner = payload.payload
        if self.mode == "gateway":  # it never reached the seller
            h.send_response(502)
            h.end_headers()
            return
        if self.mode == "refuse":
            return self._ask(h, "invalid_batch_settlement_evm_voucher (demo)")
        cid = str(inner["voucher"]["channelId"]).lower()
        book = self.channels.setdefault(cid, {"balance": 0, "charged": 0, "claimed": 0})
        if inner.get("type") == "refund":  # cooperative: claim what's owed, and the rest back, in one transaction
            return self._refunded(h, cid, book, inner)
        if self.hold is not None:
            self.hold.wait()
        tx = ""
        if inner.get("type") == "deposit":  # the facilitator moves it into escrow, on-chain
            amount = int(inner["deposit"]["amount"])
            book["balance"] += amount
            tx = self.node.emit("Deposited", cid, inner["channelConfig"]["payer"], amount, book["balance"])
        book["charged"] += int(self.price)
        if self.mode == "lost":  # it moved, but the buyer never hears so
            h.send_response(502)
            h.end_headers()
            return
        if self.mode == "pending":  # it moved, but the facilitator couldn't confirm it in time: it names it
            sr = SettleResponse(
                success=False,
                error_reason="settlement_pending",
                transaction=tx,
                network=NET,
                payer=inner["channelConfig"]["payer"].lower(),
            )
            h.send_response(402)
            h.send_header("PAYMENT-RESPONSE", encode_payment_response_header(sr))
            h.end_headers()
            return
        state = {
            "channelId": cid,
            "balance": str(book["balance"]),
            "totalClaimed": str(book["claimed"]),
            "chargedCumulativeAmount": str(book["charged"]),
        }
        sr = SettleResponse(
            success=True,
            transaction=tx,
            network=NET,
            payer=inner["channelConfig"]["payer"].lower(),
            amount="",
            extra={"channelState": state, "chargedAmount": self.price},
        )
        answer = encode_payment_response_header(sr)
        if self.says is not None:
            said = {**json.loads(base64.b64decode(answer)), **self.says}
            answer = base64.b64encode(json.dumps(said).encode()).decode()
        h.send_response(self.answers)
        h.send_header("PAYMENT-RESPONSE", answer)
        h.end_headers()
        h.wfile.write(b"ok")

    def _refunded(self, h, cid, book, inner):
        owed, back = book["charged"] - book["claimed"], book["balance"] - book["charged"]
        events = [("Claimed", cid, AUTHORIZER, owed, book["charged"])] if owed > 0 else []
        tx = self.node.emit_together([*events, ("Refunded", cid, AUTHORIZER, back)])
        book["claimed"], book["balance"] = book["charged"], book["charged"]
        state = {"channelId": cid, "balance": str(book["balance"]), "totalClaimed": str(book["claimed"])}
        state["chargedCumulativeAmount"] = str(book["charged"])
        sr = SettleResponse(
            success=True,
            transaction=tx,
            network=NET,
            payer=inner["channelConfig"]["payer"].lower(),
            amount=str(back),
            extra={"channelState": state},
        )
        h.send_response(200)
        h.send_header("PAYMENT-RESPONSE", encode_payment_response_header(sr))
        h.end_headers()
        h.wfile.write(b"ok")

    def claim(self, channel: str) -> str:
        """The receiver claims all it charged so far, from escrow (Claimed); its transaction."""
        book = self.channels[channel.lower()]
        delta, book["claimed"] = book["charged"] - book["claimed"], book["charged"]
        return self.node.emit("Claimed", channel, AUTHORIZER, delta, book["charged"])

    def refund(self, channel: str) -> str:
        """A cooperative refund: what the receiver didn't claim goes back to the payer (Refunded); its transaction."""
        book = self.channels[channel.lower()]
        back, book["balance"] = book["balance"] - book["claimed"], book["claimed"]
        return self.node.emit("Refunded", channel, AUTHORIZER, back)

    def withdrawn(self, channel: str) -> str:
        """The payer took back what the receiver didn't claim, once the withdraw delay had passed, without the receiver
        (WithdrawFinalized); its transaction."""
        book = self.channels[channel.lower()]
        back, book["balance"] = book["balance"] - book["claimed"], book["claimed"]
        return self.node.emit("WithdrawFinalized", channel, RECEIVER, back)


def _addresses(query: dict) -> list[str]:
    """A log query's addresses, lower-case: JSON-RPC takes one or a list (web3 sends a list), as a node does."""
    found = query.get("address")
    return [str(a).lower() for a in (found if isinstance(found, list) else [found])]
