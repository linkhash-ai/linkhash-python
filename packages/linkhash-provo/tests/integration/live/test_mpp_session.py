"""Live, on Tempo's Moderato testnet: a session paid through pympp's session manager with Provo's transport, against
pympp's own session server, then closed. The seller is a fresh account the testnet's faucet funds (it pays the fees
of its settle and close); the payer is your testnet wallet's evm_payer. The seller settles once midway, on its own;
resolve_session reads what the escrow did, and verify checks the one chain. Real test tokens (pathUSD), opt-in:
PROVO_LIVE_TESTNET=1 and $PROVO_TESTNET_WALLETS, like every live test."""

import asyncio
import json
import os
import secrets
import threading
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
from mpp.store import MemoryStore  # noqa: E402
from support.jsonrpc import json_rpc  # noqa: E402
from support.servers import stop  # noqa: E402

from linkhash.provo import NO_POLICY, LocalSigner, payment, verify  # noqa: E402
from linkhash.provo.rails.mpp import MPPChecks, resolve_session, session_transport  # noqa: E402

RPC = "https://rpc.moderato.tempo.xyz"
CHAIN = 42431
PATH_USD = "0x20c0000000000000000000000000000000000000"
EXPLORER = "https://explore.moderato.tempo.xyz/tx/"


class Seller:
    """pympp's session server on 127.0.0.1, its handler run on an event loop of its own."""

    def __init__(self, account):
        self.account, self.store = account, MemoryStore()
        self.server = Mpp(
            methods=tempo_server.session(
                account=account, currency=PATH_USD, chain_id=CHAIN, rpc_url=RPC, store=self.store
            ),
            realm="127.0.0.1",
            secret_key=secrets.token_hex(32),
        )
        self.loop = asyncio.new_event_loop()
        self.looping = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.looping.start()
        s = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def _serve(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0)) or None
                request = PaymentRequest(self.command, s.url, headers=dict(self.headers), body=body)
                route = s.server.session(amount="0.001", unit_type="request", suggested_deposit="0.005")
                result = asyncio.run_coroutine_threadsafe(route(request), s.loop).result(timeout=180)
                if result.status != 200:
                    r = result.challenge
                elif result.response is not None:  # the method answered it itself: a top-up, a close
                    r = result.response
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

            do_GET = do_POST = _serve

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.http.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.http.server_port}/route"

    def close(self) -> None:
        """Stop the server, its listening socket closed, then the handler's event loop."""
        stop(self.http)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.looping.join(timeout=10)
        self.loop.close()

    def settle(self, channel: str) -> str:
        from mpp.methods.tempo.session.server import settle

        return asyncio.run_coroutine_threadsafe(
            settle(self.store, channel, account=self.account, rpc_url=RPC), self.loop
        ).result(timeout=180)


def test_a_session_on_moderato():
    payer = TempoAccount.from_key(json.loads(WALLETS_FILE.read_text())["evm_payer"]["key"])
    seller_account = TempoAccount.from_key("0x" + secrets.token_hex(32))
    json_rpc(RPC, "tempo_fundAddress", [seller_account.address])  # the testnet faucet: the seller's fees
    seller = Seller(seller_account)
    try:
        signer = LocalSigner.generate()

        async def go():
            saved: list = []

            async def buy(key):
                prev = saved[-1].receipt_hash if saved else None
                with payment(agent_name="route-agent", idempotency_key=key, prev_hash=prev) as p:
                    response = await m.fetch(seller.url)
                assert response.status_code == 200, response.text
                saved.extend(p.receipts)

            async with tempo_client.session_manager(
                account=payer, max_deposit="0.01", rpc_url=RPC, transport=session_transport(signer, policy=NO_POLICY)
            ) as m:
                await buy("route-0")
                await buy("route-1")
                settled_tx = seller.settle(m.channel_id)  # the seller settles what it has, on its own
                await buy("route-2")
                await m.close()
            saved.extend(resolve_session(saved, prev_hash=saved[-1].receipt_hash, signer=signer))
            return saved, settled_tx

        saved, settled_tx = asyncio.run(go())
        rs = [r.to_dict() for r in saved]
        for r in rs:
            tx = r["railReference"]
            amount = (r["amountSettled"] or r["intent"]["maxMoney"])["amount"]
            print(r["outcome"]["status"], amount, EXPLORER + tx if tx else "")
        assert [r["outcome"]["status"] for r in rs] == [
            "escrowed",  # the open's deposit (0.005)
            "pending",
            "pending",
            "pending",
            "settled",  # the seller's settlement midway (0.002)
            "settled",  # the close's (0.001)
            "released",  # the rest back (0.002)
        ]
        assert rs[4]["railReference"] == settled_tx
        assert [r["amountSettled"]["amount"] for r in rs if r["amountSettled"]] == ["0.005", "0.002", "0.001", "0.002"]
        report = verify(rs, [signer.public_key()], checks=[MPPChecks()])
        assert report.ok and report.chains == 1, report
        assert resolve_session(saved, prev_hash=saved[-1].receipt_hash, signer=signer) == []
    finally:  # the seller's server and loop, stopped even when a check fails
        seller.close()
