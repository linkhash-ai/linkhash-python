"""A local x402 seller for the quickstart. It asks for 0.01 USDC on Base Sepolia,
like a real seller, but it settles nothing: it accepts any signed payment and
answers with a placeholder transaction (0xabab…). No wallet, funds or network
needed. To pay for real, point your client at a real seller instead."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from x402.http.utils import encode_payment_required_header, encode_payment_response_header
from x402.schemas import PaymentRequired, PaymentRequirements, ResourceInfo, SettleResponse

NETWORK = "eip155:84532"  # Base Sepolia
USDC = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"  # Base Sepolia's test USDC
PAY_TO = "0x1111111111111111111111111111111111111111"
PLACEHOLDER_TX = "0x" + "ab" * 32


def start() -> str:
    """Start the seller on a free local port, in the background. Returns its URL."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_GET(self):
            if not self.headers.get("PAYMENT-SIGNATURE"):  # not paid yet: ask for 0.01 USDC
                required = PaymentRequired(
                    resource=ResourceInfo(url=url),
                    accepts=[
                        PaymentRequirements(
                            scheme="exact",
                            network=NETWORK,
                            asset=USDC,
                            amount="10000",  # 0.01 USDC (6 decimals)
                            pay_to=PAY_TO,
                            max_timeout_seconds=120,
                            extra={"name": "USDC", "version": "2"},
                        )
                    ],
                )
                self.send_response(402)
                self.send_header("PAYMENT-REQUIRED", encode_payment_required_header(required))
                self.end_headers()
                return
            settled = SettleResponse(success=True, transaction=PLACEHOLDER_TX, network=NETWORK)  # nothing settles
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("PAYMENT-RESPONSE", encode_payment_response_header(settled))
            self.end_headers()
            self.wfile.write(json.dumps({"forecast": "Lisbon: sunny, 24°C (made up)"}).encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    url = f"http://127.0.0.1:{server.server_address[1]}/forecast"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return url
