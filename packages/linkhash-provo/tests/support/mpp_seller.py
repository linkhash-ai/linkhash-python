"""A local MPP seller for offline tests, and a payer method that needs no chain.

The seller answers like a real one, with pympp's own types (a Challenge in
WWW-Authenticate, a Payment-Receipt on success, RFC 9457 problems), in each of
the ways a real one can: ok | problem | forbidden | error | lost | again (it
turns the credential down and asks again, with a fresh challenge).
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from mpp import Challenge, Credential, Receipt
from mpp.methods import Method
from mpp.runtime import ClientMethod

from support.servers import Served

PATH_USD = "0x20c0000000000000000000000000000000000000"  # 6 decimals, in the adapter's table
RECIPIENT = "0x742d35Cc6634c0532925a3b844bC9e7595F8fE00"
TX = "0x" + "cd" * 32


PAYER = "0xa623F74Bc34E8033889a346402877b9E8FA4Bc77"  # the payer the stand-in method names


class StubMppSeller(Served):
    def __init__(self):
        self.mode, self.amount, self.currency, self.paid, self.challenges = "ok", "10000", PATH_USD, 0, 0
        # mode "problem": the status and the problem type it answers (after paymentauth.org's /problems/)
        self.problem_with = (402, "verification-failed")
        self.problem_asks_again = False  # mode "problem": a fresh challenge with the problem, as pympp's server sends
        s = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                auth = self.headers.get("Authorization") or ""
                if not auth.startswith("Payment "):
                    return s._ask(self)
                Credential.from_authorization(auth)  # a well-formed credential, or this raises
                s.paid += 1
                if s.mode == "lost":
                    self.close_connection = True  # no reply at all
                    return
                if s.mode == "problem":
                    fresh = s._challenge() if s.problem_asks_again else None
                    return s._problem(self, *s.problem_with, "signature does not match", fresh)
                if s.mode == "again":
                    return s._ask(self)
                if s.mode == "forbidden":
                    return s._problem(self, 403, "verification-failed", "credential already used")
                if s.mode == "error":
                    return s._problem(self, 500, "internal-payment-error", "settlement crashed")
                body = b'{"data": "ok"}'
                self.send_response(200)
                self.send_header("Payment-Receipt", Receipt.success(TX).to_payment_receipt())
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/data"

    def _ask(self, h):
        c = self._challenge()
        h.send_response(402)
        h.send_header("WWW-Authenticate", c.to_www_authenticate("127.0.0.1"))
        h.send_header("Content-Length", "0")
        h.end_headers()

    def _challenge(self) -> Challenge:
        self.challenges += 1
        return Challenge.create(
            secret_key="stub-secret",
            realm="127.0.0.1",
            method="tempo",
            intent="charge",
            request={
                "amount": self.amount,
                "currency": self.currency,
                "recipient": RECIPIENT,
                "methodDetails": {"chainId": 42431},
            },
            expires="2099-01-01T00:00:00Z",
        )

    @staticmethod
    def _problem(h, status, slug, detail, fresh=None):
        # slug: after paymentauth.org's /problems/; or a whole type URL (another site's); or None for no type
        kind = slug if slug is None or slug.startswith("http") else f"https://paymentauth.org/problems/{slug}"
        body = json.dumps({**({"type": kind} if kind else {}), "title": slug, "detail": detail})
        h.send_response(status)
        h.send_header("Content-Type", "application/problem+json")
        if fresh is not None:  # a challenge to pay afresh, beside the problem
            h.send_header("WWW-Authenticate", fresh.to_www_authenticate("127.0.0.1"))
        h.send_header("Content-Length", str(len(body)))
        h.end_headers()
        h.wfile.write(body.encode())


def payer(max_amount: int | None = None, *, push: bool = True) -> ClientMethod:
    """A tempo/charge client method, with pympp's own max_amount wording. push=True pays by
    naming a transaction hash, as tempo's push mode does once its transfer is mined (so the
    money has moved before the seller answers); push=False sends a signed transaction for the
    seller to broadcast, as pull mode does (nothing moves until the seller accepts it)."""

    async def create(params) -> str:
        challenge = params.challenge
        if max_amount is not None and int(challenge.request["amount"]) > max_amount:
            raise ValueError("Tempo charge amount exceeds max_amount.")
        body = {"type": "hash", "hash": TX} if push else {"type": "transaction", "signature": "0x" + "02" * 40}
        return Credential(  # source: MPP's own "who paid" (a did:pkh), as Tempo's charge method sets it
            challenge=challenge.to_echo(), payload=body, source=f"did:pkh:eip155:42431:{PAYER}"
        ).to_authorization()

    def tx_hash(credential):  # push: the broadcast's hash; pull: the signed transaction's own hash
        return credential.payload.get("hash") or TX

    return ClientMethod(
        method=Method(name="tempo", intent="charge", request_model=dict, payload_model=dict),
        create_credential=create,
        transaction_hash=tx_hash,
    )


def tempo_ask(amount: str, *, realm: str = "127.0.0.1", currency: str = PATH_USD, decimals=None) -> dict:
    """One tempo/charge challenge for ChallengeSeller (decimals: a stated methodDetails.decimals)."""
    details = {"chainId": 42431} if decimals is None else {"chainId": 42431, "decimals": decimals}
    request = {"amount": amount, "currency": currency, "recipient": RECIPIENT, "methodDetails": details}
    return {"realm": realm, "method": "tempo", "intent": "charge", "request": request}


class ChallengeSeller(StubMppSeller):
    """Asks with the challenges in self.asks (tempo_ask(...) dicts), one WWW-Authenticate
    header each, in order; pays like StubMppSeller."""

    def __init__(self):
        super().__init__()
        self.asks = [tempo_ask(self.amount)]

    def _ask(self, h):
        self.challenges += 1
        h.send_response(402)
        for a in self.asks:
            c = Challenge.create(secret_key="stub-secret", expires="2099-01-01T00:00:00Z", **a)
            h.send_header("WWW-Authenticate", c.to_www_authenticate(a["realm"]))
        h.send_header("Content-Length", "0")
        h.end_headers()


class X402OfferSeller(Served):
    """An x402 seller (a PAYMENT-REQUIRED offer, USDC on Base Sepolia) for pympp's evm method:
    mode ok answers 200 with x402's PAYMENT-RESPONSE; mode lost drops the paid retry."""

    USDC = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"

    def __init__(self, *, network="eip155:84532", asset=USDC):
        from x402.http.utils import encode_payment_required_header
        from x402.schemas import PaymentRequired, PaymentRequirements, ResourceInfo

        self.mode, self.paid = "ok", 0
        s = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                if self.headers.get("PAYMENT-SIGNATURE"):
                    s.paid += 1
                    if s.mode == "lost":
                        self.close_connection = True
                        return
                    from mpp.x402 import SettleResponse, encode_payment_response

                    settled: SettleResponse = {"success": True, "transaction": TX, "network": network, "payer": PAYER}
                    self.send_response(200)
                    self.send_header("PAYMENT-RESPONSE", encode_payment_response(settled))
                    self.send_header("Content-Length", "2")
                    self.end_headers()
                    self.wfile.write(b"{}")
                    return
                offer = PaymentRequired(
                    resource=ResourceInfo(url=s.url),
                    accepts=[
                        PaymentRequirements(
                            scheme="exact",
                            network=network,
                            asset=asset,
                            amount="10000",
                            pay_to=RECIPIENT,
                            max_timeout_seconds=120,
                            extra={"name": "USDC", "version": "2"},
                        )
                    ],
                )
                self.send_response(402)
                self.send_header("PAYMENT-REQUIRED", encode_payment_required_header(offer))
                self.send_header("Content-Length", "0")
                self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/data"
