"""A local EVM JSON-RPC node for offline tests: it says an EIP-3009 authorization was
used, in a transaction whose Transfer log it returns, on a chain with 2-second blocks.
answers overrides a method's result (a value, or a function of the params)."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from support.servers import Served

SETTLE_TX = "0x" + "ab" * 32


class EvmNode(Served):
    def __init__(self, answers: dict | None = None, latest: int = 10_000):
        self.calls: list[str] = []
        self.answers = dict(answers or {})
        s = self
        now = int(time.time())

        def default(method, params):
            if method == "eth_call":
                return "0x" + "0" * 63 + "1"  # authorizationState: used
            if method == "eth_blockNumber":
                return hex(latest)
            if method == "eth_getBlockByNumber":
                n = latest if params[0] == "latest" else int(params[0], 16)
                return {"number": hex(n), "timestamp": hex(now - (latest - n) * 2)}
            if method == "eth_getLogs":
                return [{"transactionHash": SETTLE_TX, "data": "0x", "topics": []}]
            return None

        class H(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_POST(self):
                req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                method, params = req["method"], req.get("params") or []
                s.calls.append(method)
                answer = s.answers.get(method, default)
                result = answer(method, params) if callable(answer) else answer
                body = json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": result}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
