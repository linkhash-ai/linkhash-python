"""Live, on Tempo's Moderato testnet: plain MPP payments (Tempo's charge intent) through pympp's client with Provo's
attach, paid with provo.apay, against pympp's own charge server. The payer is your testnet wallet's evm_payer (the
testnet's faucet tops it up when it runs low); the seller is the wallet's evm_seller, or a fresh address. One request
settles, its transaction on the chain; the next one's reply is lost on purpose, after the seller has broadcast its
transfer, and resolve reads the chain to settle it. The three receipts are one chain, verified. Real test tokens
(pathUSD), opt-in: PROVO_LIVE_TESTNET=1 and $PROVO_TESTNET_WALLETS, like every live test.

    PROVO_LIVE_TESTNET=1 PROVO_TESTNET_WALLETS=... \\
    uv run --group rails pytest tests/integration/live/test_mpp_charge.py -v -s
"""

import asyncio
import json
import os
import secrets
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytest.importorskip("mpp", reason="install with: uv run --group rails ...")

WALLETS_FILE = Path(os.environ.get("PROVO_TESTNET_WALLETS", "")).expanduser()
if os.environ.get("PROVO_LIVE_TESTNET") != "1":
    pytest.skip("set PROVO_LIVE_TESTNET=1 to run live testnet payments", allow_module_level=True)
if not WALLETS_FILE.is_file():
    pytest.skip("set PROVO_TESTNET_WALLETS to your testnet wallet file (docs/testnets.md)", allow_module_level=True)

from mpp.methods.tempo import TempoAccount  # noqa: E402
from mpp.methods.tempo import client as tempo_client  # noqa: E402
from mpp.methods.tempo import server as tempo_server  # noqa: E402
from mpp.server import Mpp  # noqa: E402
from mpp.server import Request as PaymentRequest  # noqa: E402
from mpp.server import Response as PaymentResponse  # noqa: E402
from support.jsonrpc import json_rpc  # noqa: E402
from support.servers import stop  # noqa: E402
from support.values import present  # noqa: E402

from linkhash import provo  # noqa: E402
from linkhash.provo import NO_POLICY, LocalSigner, verify  # noqa: E402
from linkhash.provo.rails import mpp  # noqa: E402
from linkhash.provo.rails.mpp import MPPChecks  # noqa: E402

RPC = "https://rpc.moderato.tempo.xyz"
CHAIN = 42431
PATH_USD = "0x20c0000000000000000000000000000000000000"
EXPLORER = "https://explore.moderato.tempo.xyz/tx/"
PRICE = "0.001"  # pathUSD a request
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"  # TIP-20's Transfer event


class Seller:
    """pympp's charge server on 127.0.0.1, its handler run on an event loop of its own. lose_next: the next paid
    request's reply is dropped after pympp has broadcast its transfer and seen it confirmed. restart_next: the next
    paid request reaches a server started again with a new challenge secret, as after a restart that makes one (or a
    rotation), which can't recognize the challenge it issued. credentials: each credential it was sent (the
    Authorization header)."""

    def __init__(self, recipient: str):
        self.lose_next, self.restart_next, self.credentials = False, False, []
        self.server = self.started(recipient)
        self.loop = asyncio.new_event_loop()
        self.looping = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.looping.start()
        s = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                if self.headers.get("Authorization"):
                    s.credentials.append(self.headers["Authorization"])
                    if s.restart_next:
                        s.restart_next, s.server = False, s.started(recipient)
                request = PaymentRequest("GET", s.url, headers=dict(self.headers))
                route = s.server.charge(amount=PRICE, description="a route")
                result = asyncio.run_coroutine_threadsafe(route(request), s.loop).result(timeout=180)
                if result.status != 200:
                    r = result.challenge
                elif s.lose_next:  # paid, the transfer on the chain, but the buyer never hears so
                    s.lose_next = False
                    self.close_connection = True
                    return
                else:
                    r = result.with_receipt(PaymentResponse.json({"route": "ok"}))
                payload = r.body or b""
                self.send_response(r.status)
                for k, v in dict(r.headers).items():
                    if k.lower() != "content-length":
                        self.send_header(k, v)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.http.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.http.server_port}/route"

    def close(self) -> None:
        """Stop the server, its listening socket closed, then the handler's event loop."""
        stop(self.http)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.looping.join(timeout=10)
        self.loop.close()

    @staticmethod
    def started(recipient: str) -> Mpp:
        return Mpp(
            methods=tempo_server.charge(chain_id=CHAIN, currency=PATH_USD, recipient=recipient, rpc_url=RPC),
            realm="127.0.0.1",
            secret_key=secrets.token_hex(32),
        )


def _path_usd(address: str) -> int:
    """The address's pathUSD, in atomic units (6 decimals)."""
    data = "0x70a08231" + address.lower().removeprefix("0x").rjust(64, "0")  # balanceOf(address)
    return int(json_rpc(RPC, "eth_call", [{"to": PATH_USD, "data": data}, "latest"]), 16)


def _funded(account) -> None:
    """At least 1 pathUSD for the payer: the testnet's faucet tops it up when it has less (1,000,000 a call)."""
    if _path_usd(account.address) >= 10**6:
        return
    json_rpc(RPC, "tempo_fundAddress", [account.address])
    deadline = time.monotonic() + 60
    while _path_usd(account.address) < 10**6:
        assert time.monotonic() < deadline, "the Moderato faucet didn't fund the payer"
        time.sleep(2)


def test_mpp_charges_on_moderato():
    wallets = json.loads(WALLETS_FILE.read_text())
    payer = TempoAccount.from_key(wallets["evm_payer"]["key"])
    _funded(payer)
    recipient = (wallets.get("evm_seller") or {}).get("address") or TempoAccount.from_key(
        "0x" + secrets.token_hex(32)
    ).address
    seller, signer, run = Seller(recipient), LocalSigner.generate(), uuid.uuid4().hex[:12]
    try:
        method = tempo_client.charge(
            account=payer, chain_id=CHAIN, currency=PATH_USD, rpc_url=RPC, max_amount="1", max_amount_decimals=6
        )

        async def go():
            http = mpp.attach(signer, [method], policy=NO_POLICY, timeout=180)
            try:
                paid = await provo.apay(
                    seller.url, rails=[http], agent_name="route-agent", idempotency_key=f"{run}-0", prev_hash=None
                )
                seller.lose_next = True
                assert paid.receipt is not None
                lost = await provo.apay(
                    seller.url,
                    rails=[http],
                    agent_name="route-agent",
                    idempotency_key=f"{run}-1",
                    prev_hash=paid.receipt.receipt_hash,
                )
                return paid, lost
            finally:
                await http.aclose()

        paid, lost = asyncio.run(go())
        assert paid.receipt is not None
        r = paid.receipt.to_dict()
        assert r["outcome"]["status"] == "settled", r["outcome"]
        assert r["amountSettled"]["amount"] == PRICE and str(r["railReference"]).startswith("0x")
        print(f"\nsettled: {EXPLORER}{r['railReference']}")

        assert lost.receipt is not None
        assert lost.receipt.status == "settlement_unknown" and lost.error is not None, lost.receipt.outcome
        # Moderato's RPC, by default
        done = mpp.resolve(lost.receipt, prev_hash=lost.receipt.receipt_hash, signer=signer)
        assert done is not None, "the lost reply's transfer wasn't found on the chain"
        d = done.to_dict()
        assert d["outcome"]["status"] == "settled" and d["railDetail"]["resolvesReceiptId"] == lost.receipt.receipt_id
        print(f"resolved from the chain: {EXPLORER}{d['railReference']}")

        receipts = [paid.receipt.to_dict(), lost.receipt.to_dict(), d]
        report = verify(receipts, [signer.public_key()], checks=[MPPChecks()])
        assert report.ok, report.error
    finally:  # the seller's server and loop, stopped even when a check fails
        seller.close()


def test_a_pushed_payment_has_moved_before_the_seller_answers():
    """Push mode (pympp's client asked for it): pympp broadcasts the transfer itself and hands the seller its hash
    only once it succeeded, so the money has moved before the seller answers. The seller accepts it: Provo records it
    settled, and the chain agrees: the transfer succeeded, paying the recipient the price. The same credential
    presented again gets pympp's own server's 403 (verification-failed: the hash is used), and nothing more moves: a
    403 after a push comes after the money moved (POV §10.2). Rerun at every pympp release, with the offline
    tests/unit/rails/mpp/test_mpp_push.py."""
    import httpx

    wallets = json.loads(WALLETS_FILE.read_text())
    payer = TempoAccount.from_key(wallets["evm_payer"]["key"])
    _funded(payer)
    recipient = TempoAccount.from_key("0x" + secrets.token_hex(32)).address  # fresh: its balance starts at 0
    seller, signer = Seller(recipient), LocalSigner.generate()
    try:
        method = tempo_client.charge(
            account=payer,
            chain_id=CHAIN,
            currency=PATH_USD,
            rpc_url=RPC,
            max_amount="1",
            max_amount_decimals=6,
            mode="push",
        )

        async def go():
            http = mpp.attach(signer, [method], policy=NO_POLICY, timeout=180)
            try:
                key = f"push-{uuid.uuid4().hex[:12]}"
                return await provo.apay(
                    seller.url, rails=[http], agent_name="route-agent", idempotency_key=key, prev_hash=None
                )
            finally:
                await http.aclose()

        r = present(asyncio.run(go()).receipt).to_dict()
        assert r["outcome"]["status"] == "settled", r["outcome"]
        print(f"\npushed: {EXPLORER}{r['railReference']}")
        tx = json_rpc(RPC, "eth_getTransactionReceipt", [r["railReference"]])  # the chain, read on its own
        to_recipient = [
            int(lg["data"], 16)
            for lg in tx["logs"]
            if lg["address"].lower() == PATH_USD
            and lg["topics"][0] == TRANSFER
            and lg["topics"][2][-40:] == recipient[2:].lower()
        ]
        assert tx["status"] == "0x1" and to_recipient == [1000] and _path_usd(recipient) == 1000  # PRICE, 6 decimals
        (credential,) = seller.credentials  # pympp sent the hash once
        again = httpx.get(seller.url, headers={"Authorization": credential}, timeout=60)
        assert again.status_code == 403 and again.json()["type"].endswith("/verification-failed"), again.text
        assert _path_usd(recipient) == 1000  # the refusal moved nothing back
    finally:  # the seller's server and loop, stopped even when a check fails
        seller.close()


def test_a_pushed_payment_the_seller_refuses_has_still_moved():
    """Push mode, and a seller that can't take the credential: started again with a new challenge secret since it
    asked, it can't recognize its own challenge (pympp's own server answers 402). The transfer had already moved: the
    chain shows it paying the recipient the price, pympp sent the hash once and didn't pay again, and Provo's receipt
    is failed · credential_invalid with railDetail.mode "push" and the transfer's hash, which the policy its client
    was attached with keeps counted as spent (POV §10.2)."""
    wallets = json.loads(WALLETS_FILE.read_text())
    payer = TempoAccount.from_key(wallets["evm_payer"]["key"])
    _funded(payer)
    recipient = TempoAccount.from_key("0x" + secrets.token_hex(32)).address  # fresh: its balance starts at 0
    seller, signer = Seller(recipient), LocalSigner.generate()
    seller.restart_next = True
    try:
        method = tempo_client.charge(
            account=payer,
            chain_id=CHAIN,
            currency=PATH_USD,
            rpc_url=RPC,
            max_amount="1",
            max_amount_decimals=6,
            mode="push",
        )
        limits = provo.policy(policy_id="routes", budget={"pathUSD": "0.01"}, receipts=[])

        async def go():
            http = mpp.attach(signer, [method], policy=limits, timeout=180)
            try:
                key = f"refused-{uuid.uuid4().hex[:12]}"
                return await provo.apay(
                    seller.url, rails=[http], agent_name="route-agent", idempotency_key=key, prev_hash=None
                )
            finally:
                await http.aclose()

        r = present(asyncio.run(go()).receipt).to_dict()
        o, detail = r["outcome"], r["railDetail"]
        assert (o["status"], o["error"]["code"]) == ("failed", "credential_invalid"), o
        assert detail["mode"] == "push", detail
        print(f"\npushed, then refused: {EXPLORER}{detail['txHash']}")
        tx = json_rpc(RPC, "eth_getTransactionReceipt", [detail["txHash"]])  # the chain, read on its own
        to_recipient = [
            int(lg["data"], 16)
            for lg in tx["logs"]
            if lg["address"].lower() == PATH_USD
            and lg["topics"][0] == TRANSFER
            and lg["topics"][2][-40:] == recipient[2:].lower()
        ]
        assert tx["status"] == "0x1" and to_recipient == [1000] and _path_usd(recipient) == 1000  # PRICE, 6 decimals
        assert len(seller.credentials) == 1  # pympp didn't pay again after the 402
        assert limits.spent == {"pathUSD": "0.001"} and limits.held == {}
        assert verify([r], [signer.public_key()], checks=[MPPChecks()]).ok
    finally:  # the seller's server and loop, stopped even when a check fails
        seller.close()
