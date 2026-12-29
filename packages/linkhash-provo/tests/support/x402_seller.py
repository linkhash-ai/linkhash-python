"""A local x402 seller for offline tests: answers like a real one (v1 or v2),
in each of the ways a real one can (settled, failed, pending, lost, refused)."""

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from x402.http.utils import (
    decode_payment_signature_header,
    encode_payment_required_header,
    encode_payment_response_header,
)
from x402.schemas import PaymentRequired, PaymentRequirements, ResourceInfo, SettleResponse
from x402.schemas.v1 import PaymentRequiredV1, PaymentRequirementsV1

from support.servers import Served

NET, V1NET = "eip155:84532", "base-sepolia"
FACILITATOR = "0x" + "fa" * 20  # the upto facilitator its offers name (the address it settles from)
USDC = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"  # in the SDK's own token table
OTHER = "0x00000000000000000000000000000000000000aa"  # not in any table
PAYTO = "0x1111111111111111111111111111111111111111"
TX = "0x" + "ab" * 32


class StubSeller(Served):
    """mode: ok | fail (as fail_with says) | pending | lost | refuse. extra: the requirements' extra. answer: a status
    to answer instead of asking for payment (a 404, a 503). needs: a header it asks for payment
    only with, else 401 ({name: value}). tls_dir: serve HTTPS, with a self-signed certificate
    written there (self.ca, to trust it). gate: a threading.Barrier each paid request waits at
    before it's answered, so payments made at once are all in flight together. keep_alive: answer over HTTP/1.1,
    keeping each connection open for the next request, as a real seller's server does (every answer says its
    length); else HTTP/1.0, which closes it after each. connections: how many it has accepted."""

    def __init__(self, tls_dir=None, keep_alive=False):
        self.version, self.mode, self.price, self.asset, self.paid = 2, "ok", "10000", USDC, 0
        self.refusal = None  # what it says when it refuses a payment it was sent (mode "refuse")
        self.price_after = None  # the price it asks again at then (mode "refuse"), atomic; None: the same
        self.scheme = "exact"  # or "upto" (v2): the most it may charge is its price; it charges settles_at
        self.network = NET  # the CAIP-2 network its offers (v2) are on
        self.pay_to = PAYTO  # the address its offers (v2) pay
        self.valid_for = 120  # max_timeout_seconds its offers give (the SDK signs validBefore = now + it)
        self.settles: dict | None = None  # what its settlement reply says instead, by SettleResponse field, mode "ok"
        self.adds: dict = {}  # members of its own its settlement reply has too
        self.settles_at = None  # what its settlement reports it charged, atomic (the facilitator's amount); None: none
        self.again_in_v1_header = False  # it asks again (mode "refuse") with a version-1 payload in PAYMENT-REQUIRED
        # mode "fail": the facilitator's errorReason (one x402 2.28.0 declares), and the transaction it names ("": none)
        self.fail_with = ("invalid_exact_evm_insufficient_balance", "")
        self.extra, self.answer, self.needs = {"name": "USDC", "version": "2"}, None, {}
        self.with_resource = True  # the SDK's own HTTP server always sends it
        self.headers_seen = []
        self.extensions = None  # what its 402 declares (v2), e.g. x402's payment-identifier
        self.more = []  # other offers its 402 makes after its own (v2): (asset, atomic amount) each
        self.payloads = []  # each payment it was sent (v2), as the SDK decodes it
        self.gate = None
        self.connections = 0
        self.body = b"ok"  # what its paid answer carries
        s = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1" if keep_alive else "HTTP/1.0"

            def setup(self):
                s.connections += 1
                super().setup()

            def log_message(self, format, *args):
                pass

            def do_GET(self):
                s.headers_seen.append(dict(self.headers))
                v1 = s.version == 1
                if s.answer or any(self.headers.get(k) != v for k, v in s.needs.items()):
                    self.send_response(s.answer or 401)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if not self.headers.get("X-PAYMENT" if v1 else "PAYMENT-SIGNATURE"):
                    return s._ask(self)
                s.paid += 1
                if not v1:
                    s.payloads.append(decode_payment_signature_header(self.headers["PAYMENT-SIGNATURE"]))
                if s.gate is not None:
                    s.gate.wait()
                if s.mode == "refuse":
                    if s.price_after is not None:  # it asks again, at another price
                        s.price = s.price_after
                    if s.again_in_v1_header:
                        return s._ask_v1_in_header(self, s.refusal)
                    return s._ask(self, s.refusal)
                if s.mode == "lost":
                    self.send_response(502)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                sr = SettleResponse(
                    success=s.mode == "ok",
                    transaction=TX if s.mode != "fail" else s.fail_with[1],
                    network=NET if not v1 else V1NET,
                    payer=None,
                    error_reason={"fail": s.fail_with[0], "pending": "settlement_pending"}.get(s.mode),
                    amount=s.settles_at,
                )
                if s.settles is not None:
                    sr = sr.model_copy(update=s.settles)
                said = encode_payment_response_header(sr)
                if s.adds:
                    said = base64.b64encode(
                        json.dumps({**json.loads(base64.b64decode(said)), **s.adds}).encode()
                    ).decode()
                self.send_response(200 if sr.success else 402)
                self.send_header("X-PAYMENT-RESPONSE" if v1 else "PAYMENT-RESPONSE", said)
                self.send_header("Content-Length", str(len(s.body)))
                self.end_headers()
                self.wfile.write(s.body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        scheme = "http"
        if tls_dir is not None:
            self.ca = _serve_tls(self.server, tls_dir)
            scheme = "https"
        self.url = f"{scheme}://127.0.0.1:{self.server.server_address[1]}/data"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def _ask(self, h, error=None):
        h.send_response(402)
        if self.version == 1:
            body = PaymentRequiredV1(
                x402_version=1,
                error=error or "",
                accepts=[
                    PaymentRequirementsV1(
                        scheme="exact",
                        network=V1NET,
                        max_amount_required=self.price,
                        resource=self.url,
                        pay_to=PAYTO,
                        max_timeout_seconds=120,
                        asset=self.asset,
                        extra=self.extra,
                    )
                ],
            )
            said = json.dumps(body.model_dump(by_alias=True, exclude_none=True)).encode()
            h.send_header("Content-Type", "application/json")
            h.send_header("Content-Length", str(len(said)))
            h.end_headers()
            h.wfile.write(said)
            return
        req = PaymentRequired(
            error=error,
            extensions=self.extensions,
            resource=ResourceInfo(url=self.url) if self.with_resource else None,
            accepts=[
                PaymentRequirements(
                    scheme=self.scheme,
                    network=self.network,
                    asset=asset,
                    amount=amount,
                    pay_to=self.pay_to,
                    max_timeout_seconds=self.valid_for,
                    extra={**self.extra, **({"facilitatorAddress": FACILITATOR} if self.scheme == "upto" else {})},
                )
                for asset, amount in [(self.asset, self.price), *self.more]
            ],
        )
        h.send_header("PAYMENT-REQUIRED", encode_payment_required_header(req))
        h.send_header("Content-Length", "0")
        h.end_headers()

    def _ask_v1_in_header(self, h, error):
        """A 402 whose PAYMENT-REQUIRED header holds a version-1 payload, which the SDK decodes too."""
        asks = PaymentRequirementsV1(
            scheme="exact",
            network=V1NET,
            max_amount_required=self.price,
            resource=self.url,
            pay_to=PAYTO,
            max_timeout_seconds=120,
            asset=self.asset,
        )
        h.send_response(402)
        h.send_header(
            "PAYMENT-REQUIRED",
            encode_payment_required_header(PaymentRequiredV1(x402_version=1, error=error, accepts=[asks])),
        )
        h.send_header("Content-Length", "0")
        h.end_headers()


def _serve_tls(server, folder) -> str:
    """Serve server over TLS with a fresh self-signed certificate for 127.0.0.1; returns its path."""
    import datetime
    import ipaddress
    import os
    import ssl

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = os.path.join(folder, "seller.pem"), os.path.join(folder, "seller-key.pem")
    with open(cert_path, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(key_path, "wb") as f:  # a throwaway key for this test run
        f.write(
            key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    return cert_path


class ForwardProxy(Served):
    """An HTTP forward proxy for plain-HTTP URLs: it passes each request on, and its answer back,
    and counts what it carried (seen)."""

    def __init__(self):
        import urllib.error
        import urllib.request

        self.seen = []
        proxy = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                proxy.seen.append(self.path)
                skip = {"host", "proxy-connection", "connection"}
                headers = {k: v for k, v in self.headers.items() if k.lower() not in skip}
                try:
                    reply = urllib.request.urlopen(urllib.request.Request(self.path, headers=headers), timeout=10)
                except urllib.error.HTTPError as e:
                    reply = e
                with reply:  # the upstream's answer (an error's too), closed once read
                    body, status, upstream = reply.read(), reply.getcode(), list(reply.headers.items())
                self.send_response(status or 502)  # the upstream's status, an error's too
                for k, v in upstream:
                    if k.lower() not in ("transfer-encoding", "connection", "content-length"):
                        self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
