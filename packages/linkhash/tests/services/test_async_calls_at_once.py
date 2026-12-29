"""Async calls to a service wait on it together: more of them at once than asyncio's default pool of threads has
(at most 32) are all at the service at the same moment, none waiting for a thread another holds."""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from linkhash.core.services import Instance
from linkhash.core.services.protocol import RemoteVault

AT_ONCE = 40  # more than the default pool's 32 threads, on any machine


class AnswersOnceAllHaveAsked(BaseHTTPRequestHandler):
    """A vault that answers no request until AT_ONCE of them have arrived: none, if they can't all be there at once."""

    protocol_version = "HTTP/1.1"
    together = threading.Barrier(AT_ONCE, timeout=10)

    def do_GET(self):
        try:
            self.together.wait()
            status, body = 200, json.dumps({"vaultId": "vault-1", "key": "00" * 32}).encode()
        except threading.BrokenBarrierError:
            status, body = 503, b"{}"
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):  # quiet: the test says what matters
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = AT_ONCE  # by default 5 wait to be accepted, and a slow machine turns the rest away


def test_more_calls_at_once_than_the_default_pool_s_threads_are_all_at_the_service_together(tmp_path):
    server = Server(("127.0.0.1", 0), AnswersOnceAllHaveAsked)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_port}"
        instance = Instance(url, key_file=tmp_path / "key.json")
        vaults = [RemoteVault(url, instance=instance) for _ in range(AT_ONCE)]  # each asks: nothing kept between them

        async def all_of_them():
            return await asyncio.gather(*(vault.aidentity() for vault in vaults))

        said = asyncio.run(all_of_them())
    finally:
        server.shutdown()
    assert [identity["vaultId"] for identity in said] == ["vault-1"] * AT_ONCE
