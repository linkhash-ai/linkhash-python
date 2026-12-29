"""MPP sessions offline: a seller that speaks pympp's session protocol (TIP-1034 payment channels on Tempo), and a
stand-in Tempo node it records the escrow's events on, for pympp's real session manager to pay through.

The seller answers like pympp's own session server, with pympp's own wire types (a tempo/session Challenge, the
session Payment-Receipt, RFC 9457 problems): an open (its signed transaction moves the deposit), a voucher per
paid request, a top-up, a cooperative close (204, its receipt naming the close transaction), and settle() for a
settlement the seller makes on its own. The node answers what pympp's client asks while signing a deposit
(eth_chainId, eth_gasPrice, eth_estimateGas), and what resolve_session asks (eth_blockNumber,
eth_getTransactionReceipt, eth_getLogs), with the escrow's events as the seller made them."""

import base64
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from eth_abi.abi import encode  # where it's defined: the package doesn't re-export it
from mpp import Challenge, Credential
from mpp.methods.tempo.session._chain import parse_credential_transaction, parse_open_call, parse_top_up_call
from mpp.methods.tempo.session._protocol import create_session_receipt, serialize_session_receipt

from support.channel_contracts import ESCROW, ESCROW_EVENTS, topic
from support.servers import Served

PATH_USD = "0x20c0000000000000000000000000000000000000"  # 6 decimals
SELLER = "0x742d35cc6634c0532925a3b844bc9e7595f8fe00"
CHAIN = 42431
KEY = "0x" + "4b" * 32  # the payer's Tempo key (offline only)


class TempoNode(Served):
    """A stand-in Tempo RPC: what pympp's session client and resolve_session ask, and the escrow's logs."""

    def __init__(self):
        self.block, self.logs, self.receipts, self.lock = 100, [], {}, threading.Lock()
        self.chain = CHAIN  # the chain it says it is on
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
                return hex(self.chain)
            if method == "eth_gasPrice":
                return hex(1)
            if method == "eth_estimateGas":
                return hex(200_000)
            if method == "eth_blockNumber":
                return hex(self.block)
            if method == "eth_getTransactionReceipt":
                return self.receipts.get(str(params[0]).lower())
            if method == "eth_getLogs":
                q = params[0]
                lo, hi = int(q["fromBlock"], 16), int(q["toBlock"], 16)
                names, channel = q["topics"][0], q["topics"][1].lower()
                return [
                    x
                    for x in self.logs
                    if lo <= int(x["blockNumber"], 16) <= hi
                    and x["address"] in _addresses(q)
                    and x["topics"][0] in names
                    and x["topics"][1] == channel
                ]
            raise ValueError(f"the stand-in node doesn't answer {method}")

    def emit(self, name: str, tx: str, **args) -> None:
        """A transaction mined in a new block, with one escrow event."""
        signature, fields = ESCROW_EVENTS[name]
        indexed = [_word(t, args[f]) for f, t, i in fields if i]
        data = encode([t for _, t, i in fields if not i], [_value(t, args[f]) for f, t, i in fields if not i])
        with self.lock:
            self.block += 1
            entry = {
                "address": ESCROW,
                "topics": [topic(signature), *indexed],
                "data": "0x" + data.hex(),
                "blockNumber": hex(self.block),
                "transactionHash": tx,
                "logIndex": hex(0),
                "removed": False,
            }
            self.logs.append(entry)
            self.receipts[tx.lower()] = {
                "transactionHash": tx,
                "blockNumber": hex(self.block),
                "status": "0x1",
                "logs": [entry],
            }  # as a node's receipt has them: what a vault reads


def _value(kind, v):
    return bytes.fromhex(v[2:]) if kind == "bytes32" else v


def _word(kind, v) -> str:
    return "0x" + encode([kind], [_value(kind, v)]).hex()


class SessionSeller(Served):
    """A seller paid through sessions: one price per request, a suggested deposit, the channel's books, and the
    ways it can answer a paid request: ok | problem | error | lost (it never reached the seller) | unheard (the seller
    took it, a deposit into escrow too, but no reply came) | reopened (the seller opened the channel, then asked again
    with a 402 whose snapshot names it)."""

    def __init__(self, node: TempoNode, *, price="10000", suggested="50000"):
        self.node, self.price, self.suggested = node, price, suggested
        self.says: dict | None = None  # members its session receipt has instead
        self.on_stale = lambda: None  # called as it does
        self.stale = 0  # how many paid requests it refuses with a fresh challenge first
        self.recipient, self.currency, self.chain = SELLER, PATH_USD, CHAIN  # whom its challenges pay, in what, where
        self.claims: int | None = None  # the accepted total its challenges say an open channel is at; None: they don't
        self.mode, self.channels, self.served = "ok", {}, 0
        self.closes_with = 204  # what it answers a close with; any other status refuses it, and settles nothing
        self.closes: list[int] = []  # the total each close it was sent is signed for
        # mode "problem": the status and the problem type it answers (after paymentauth.org's /problems/)
        self.problem_with = (402, "verification-failed")
        s = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                s._serve(self)

            def do_POST(self):
                s._serve(self)

            def do_HEAD(self):
                s._serve(self)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/route"

    def _challenge(self):
        return Challenge.create(
            secret_key=f"stale{self.stale}",
            realm="127.0.0.1",
            method="tempo",
            intent="session",
            request={
                "amount": self.price,
                "currency": self.currency,
                "recipient": self.recipient,
                "unitType": "request",
                "suggestedDeposit": self.suggested,
                "methodDetails": {"chainId": self.chain, "sessionProtocol": "v2", **self._snapshot()},
            },
            expires="2099-01-01T00:00:00Z",
        )

    def _snapshot(self) -> dict:
        """What the seller says of its latest channel, as pympp's server does for a payer to resume it."""
        if self.claims is None or not self.channels:
            return {}
        channel, book = list(self.channels.items())[-1]
        said = {"channelId": channel, "descriptor": book["descriptor"], "deposit": str(book["deposit"])}
        totals = {"acceptedCumulative": str(self.claims), "requiredCumulative": str(self.claims), "spent": "0"}
        return {"sessionSnapshot": said | totals}

    def _ask(self, h):
        h.send_response(402)
        h.send_header("WWW-Authenticate", self._challenge().to_www_authenticate("127.0.0.1"))
        h.send_header("Content-Length", "0")
        h.end_headers()

    def _serve(self, h):
        auth = h.headers.get("Authorization") or ""
        if self.stale and auth.startswith("Payment "):
            self.stale, auth = self.stale - 1, ""
            self.on_stale()
        if not auth.startswith("Payment "):
            return self._ask(h)
        credential = Credential.from_authorization(auth)
        p = credential.payload
        channel = p["channelId"].lower()
        action = p["action"]
        if action in ("open", "voucher") and self.mode in ("lost", "problem", "error"):
            if self.mode == "lost":
                h.close_connection = True
                return
            if self.mode == "problem":
                return _problem(h, *self.problem_with, "voucher signature does not match")
            return _problem(h, 500, "internal-payment-error", "settlement crashed")
        tx = None
        if action == "open":
            parsed = parse_credential_transaction(p["transaction"], escrow_contract=ESCROW, label="open")
            deposit = parse_open_call("0x" + parsed.management_call[2].hex()).deposit
            tx = "0x" + os.urandom(32).hex()
            self.channels[channel] = {
                "deposit": deposit,
                "accepted": 0,
                "spent": 0,
                "settled": 0,
                "descriptor": p["descriptor"],
            }
            self.node.emit(
                "ChannelOpened",
                tx,
                channelId=channel,
                payer=p["descriptor"]["payer"].lower(),
                payee=SELLER,
                operator="0x" + "00" * 20,
                token=PATH_USD,
                authorizedSigner=p["descriptor"]["authorizedSigner"].lower(),
                salt=p["descriptor"]["salt"],
                expiringNonceHash=p["descriptor"]["expiringNonceHash"],
                deposit=deposit,
            )
        c = self.channels[channel]
        if action == "topUp":
            parsed = parse_credential_transaction(p["transaction"], escrow_contract=ESCROW, label="topUp")
            added = parse_top_up_call("0x" + parsed.management_call[2].hex())[1]
            c["deposit"] += added
            tx = "0x" + os.urandom(32).hex()
            self.node.emit(
                "TopUp",
                tx,
                channelId=channel,
                payer=_payer(p),
                payee=SELLER,
                additionalDeposit=added,
                newDeposit=c["deposit"],
            )
        if action in ("open", "voucher"):
            cumulative = int(p["cumulativeAmount"])
            assert c["accepted"] < cumulative <= c["deposit"], "the voucher must raise the total, within the deposit"
            c["accepted"], c["spent"] = cumulative, c["spent"] + int(self.price)
            self.served += 1
        if self.mode == "unheard":
            h.close_connection = True
            return
        if self.mode == "reopened" and action == "open":
            self.claims = c["accepted"]
            return self._ask(h)
        if action == "close":
            self.closes.append(int(p["cumulativeAmount"]))
            if self.closes_with != 204:
                return _problem(h, self.closes_with, "internal-payment-error", "the close wasn't settled")
            total = max(c["spent"], c["settled"])
            tx = "0x" + os.urandom(32).hex()
            self.node.emit(
                "ChannelClosed",
                tx,
                channelId=channel,
                payer=_payer(p),
                payee=SELLER,
                settledToPayee=total,
                refundedToPayer=c["deposit"] - total,
            )
            c.update(settled=total, closed=True, signed=int(p["cumulativeAmount"]))  # signed: what the close pays up to
        receipt = create_session_receipt(
            challenge_id=credential.challenge.id,
            channel_id=p["channelId"],
            accepted_cumulative=int(p["cumulativeAmount"]) if action in ("voucher", "open", "close") else c["accepted"],
            spent=c["spent"],
            tx_hash=tx,
        )
        said = serialize_session_receipt(receipt)
        if self.says is not None:
            fields = {**json.loads(base64.urlsafe_b64decode(said + "==")), **self.says}
            said = base64.urlsafe_b64encode(json.dumps(fields).encode()).decode().rstrip("=")
        body = b"" if action in ("topUp", "close") else b'{"route": "ok"}'
        h.send_response(204 if action == "close" else 200)
        h.send_header("Payment-Receipt", said)
        h.send_header("Content-Length", str(len(body)))
        h.end_headers()
        h.wfile.write(body)

    def settle(self, channel: str) -> str:
        """The seller settles the channel's latest voucher on its own: escrow to the seller, on-chain."""
        c = self.channels[channel.lower()]
        tx = "0x" + os.urandom(32).hex()
        delta = c["accepted"] - c["settled"]
        self.node.emit(
            "Settled",
            tx,
            channelId=channel.lower(),
            payer=self.payer,
            payee=SELLER,
            cumulativeAmount=c["accepted"],
            deltaPaid=delta,
            newSettled=c["accepted"],
        )
        c["settled"] = c["accepted"]
        return tx

    @property
    def payer(self) -> str:
        from eth_account import Account

        return Account.from_key(KEY).address.lower()


def _payer(p) -> str:
    return str((p.get("descriptor") or {}).get("payer") or "0x" + "00" * 20).lower()


def _problem(h, status, slug, detail):
    body = json.dumps({"type": f"https://paymentauth.org/problems/{slug}", "title": slug, "detail": detail})
    h.send_response(status)
    h.send_header("Content-Type", "application/problem+json")
    h.send_header("Content-Length", str(len(body)))
    h.end_headers()
    h.wfile.write(body.encode())


def manager(transport, node: TempoNode, *, max_deposit="1", top_up_amount=None, any_chain=False):
    """pympp's own session manager, paying with the offline payer key, its chain the stand-in node. any_chain: it is
    given no node's address, so it pays on whichever chain a challenge names; the stand-in answers for the public node
    pympp asks there."""
    import httpx
    from mpp.methods.tempo import TempoAccount
    from mpp.methods.tempo import client as tempo

    def public_node(request: httpx.Request) -> httpx.Response:
        ask = json.loads(request.content)
        result = node._answer(ask["method"], ask.get("params") or [])
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": ask.get("id"), "result": result})

    return tempo.session_manager(
        account=TempoAccount.from_key(KEY),
        max_deposit=max_deposit,
        top_up_amount=top_up_amount,
        rpc_url=None if any_chain else node.url,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(public_node)) if any_chain else None,
        transport=transport,
    )


def _addresses(query: dict) -> list[str]:
    """A log query's addresses, lower-case: JSON-RPC takes one or a list (web3 sends a list), as a node does."""
    found = query.get("address")
    return [str(a).lower() for a in (found if isinstance(found, list) else [found])]
