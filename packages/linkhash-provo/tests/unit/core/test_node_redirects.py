"""A node's redirect is followed only on the same host: a request's headers go with it when urllib follows one, and
toncenter's API key is one of them. Every read of a node (JSON-RPC, and toncenter's API) goes through one client that
refuses the rest: json_rpc() shows the first, and check_on_chain() of a TON receipt the second, with its key. Against
local stand-ins: one that redirects, and another host it points at (on this machine, another port is another origin);
and, for a redirect from https to http, a proxy that plays the https host."""

import datetime
import itertools
import json
import os
import ssl
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from support.servers import Served, stop

from linkhash.provo import check_on_chain
from linkhash.provo.services import json_rpc

TON = "tvm:-3"
TON_RECEIPT = {
    "receiptId": "rcpt_1",
    "outcome": {"status": "settled"},
    "railReference": "aa" * 32,
    "railDetail": {
        "rail": "x402",
        "network": TON,
        "asset": "0:" + "11" * 32,
        "payTo": "0:" + "82" * 32,
        "payer": "0:" + "bf" * 32,
        "amountAtomic": "10000",
    },
}


class _Host:
    """A stand-in host: answers GET and POST with {"ok": true} and a JSON-RPC result, or redirects to `to` (a path on
    itself, or another URL). Keeps the API key of each request it is sent. padding: text that
    makes its answer long."""

    def __init__(self, to: str | None = None) -> None:
        self.to, self.keys, self.padding = to, [], ""
        host = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def answer(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))  # else Windows may drop the answer
                host.keys.append(self.headers.get("X-API-Key"))
                if host.to is not None and not self.path.startswith("/after"):
                    self.send_response(302)
                    self.send_header("Location", host.to)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                said = {"ok": True, "jsonrpc": "2.0", "id": 1, "result": "0x1", "padding": host.padding}
                raw = json.dumps(said).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = answer

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"


@pytest.fixture
def hosts():
    made: list[_Host] = []

    def host(to: str | None = None) -> _Host:
        made.append(_Host(to))
        return made[-1]

    yield host
    for h in made:
        stop(h.server)


def test_a_redirect_to_another_host_is_refused_and_nothing_reaches_it(hosts):
    """Catches what was sent to the node, toncenter's API key among it, carried to whatever host a redirect names."""
    elsewhere = hosts()
    redirecting = hosts(to=elsewhere.url + "/after")
    with pytest.raises(OSError, match="refused a redirect to another host"):
        json_rpc(redirecting.url, "eth_blockNumber", [])
    assert len(redirecting.keys) == 1 and elsewhere.keys == []


def test_a_redirect_on_the_same_host_is_followed(hosts):
    same = hosts(to="/after")
    assert json_rpc(same.url, "eth_blockNumber", []) == "0x1"
    assert len(same.keys) == 2


def test_toncenter_s_api_key_isn_t_carried_to_another_host(hosts):
    """Catches the key sent on to whatever host a redirect of toncenter's names."""
    elsewhere = hosts()
    redirecting = hosts(to=elsewhere.url + "/after")
    report = check_on_chain([TON_RECEIPT], rpc={TON: redirecting.url}, toncenter_api_key="the-key", scan_wallets=False)
    assert redirecting.keys == ["the-key"] and elsewhere.keys == []
    assert report.unanswered == ["rcpt_1"] and "refused a redirect to another host" in str(report.unchecked[0][1])


def test_toncenter_s_reply_over_16_mib_is_refused_not_read(hosts):
    """Catches toncenter's reply read to its end, however long."""
    long = hosts()
    long.padding = "x" * 16 * 2**20
    report = check_on_chain([TON_RECEIPT], rpc={TON: long.url}, scan_wallets=False)
    assert report.unanswered == ["rcpt_1"], report
    assert "longer than 16,777,216 bytes" in str(report.unchecked[0][1])


def _certificate(path, name: str) -> str:
    """A certificate for a host, signed by itself, written to path with its key."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)])
    now, day = datetime.datetime.now(datetime.UTC), datetime.timedelta(days=1)
    made = (
        x509.CertificateBuilder(subject, subject, key.public_key(), x509.random_serial_number(), now - day, now + day)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    pem, plain = serialization.Encoding.PEM, serialization.NoEncryption()
    path.write_bytes(key.private_bytes(pem, serialization.PrivateFormat.PKCS8, plain) + made.public_bytes(pem))
    return str(path)


class _HttpsHost(Served):
    """https://<name>, as a client reaches it through a proxy, which this is. Over TLS it redirects every request to
    the same host over plain http, and it answers what is then asked in the clear. Keeps the API key of each."""

    def __init__(self, name: str, certificate: str) -> None:
        self.over_tls, self.in_the_clear = [], []
        host = self
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certificate)
        redirect = f"HTTP/1.1 302 Found\r\nLocation: http://{name}/after\r\nContent-Length: 0\r\n\r\n".encode()

        class H(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_CONNECT(self):
                self.send_response(200)
                self.end_headers()
                with context.wrap_socket(self.connection, server_side=True) as tls, tls.makefile("rb") as sent:
                    asked = [line.decode().strip() for line in itertools.takewhile(lambda x: x.strip(), sent)]
                    headers = {k.lower(): v for k, _, v in (line.partition(": ") for line in asked)}
                    host.over_tls.append(headers.get("x-api-key"))
                    tls.sendall(redirect)

            def do_GET(self):
                host.in_the_clear.append(self.headers.get("X-API-Key"))
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"


ASKS = """
import json, sys
from linkhash.provo import check_on_chain
receipt, url = json.loads(sys.argv[1]), sys.argv[2]
key = {"toncenter_api_key": "the-key"}  # pragma: allowlist secret (made up)
print(check_on_chain([receipt], rpc={"tvm:-3": url}, scan_wallets=False, **key).unchecked)
"""


def test_toncenter_s_api_key_isn_t_sent_on_in_the_clear(tmp_path):
    """A redirect to the same host, from https to plain http. Catches the key sent where anyone on the way can read
    it. In a process of its own: the proxy and the certificate to trust are read from its environment."""
    certificate = _certificate(tmp_path / "host.pem", "toncenter.example")
    with _HttpsHost("toncenter.example", certificate) as host:
        proxies = dict.fromkeys(("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"), host.url)
        ran = subprocess.run(
            [sys.executable, "-c", ASKS, json.dumps(TON_RECEIPT), "https://toncenter.example"],
            env={**os.environ, **proxies, "no_proxy": "", "NO_PROXY": "", "SSL_CERT_FILE": certificate},
            capture_output=True,
            text=True,
            timeout=60,
        )
    assert ran.returncode == 0, ran.stderr[-2000:]
    assert host.over_tls == ["the-key"] and host.in_the_clear == [], ran.stdout
    assert "refused a redirect to another host" in ran.stdout
