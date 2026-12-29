"""Stopping the tests' HTTP stand-ins. A server's shutdown() only ends its loop: its listening socket stays open
until the garbage collector closes it (with a ResourceWarning), and the port stays taken until then. stop() does
both. A stand-in that keeps its server in .server is Served: close() it when done, or use it in a with-block."""

from http.server import ThreadingHTTPServer
from types import TracebackType
from typing import Any, Self


def stop(server: ThreadingHTTPServer) -> None:
    """End the server's loop and close its listening socket."""
    server.shutdown()
    server.server_close()


class CountingServer(ThreadingHTTPServer):
    """A server that counts its connections: accepted, all it has taken; ended, those that are over."""

    def __init__(self, *given: Any) -> None:
        super().__init__(*given)
        self.accepted = self.ended = 0

    def process_request(self, request: Any, client_address: Any) -> None:
        self.accepted += 1
        super().process_request(request, client_address)

    def shutdown_request(self, request: Any) -> None:
        super().shutdown_request(request)
        self.ended += 1


class Served:
    """A stand-in served over HTTP on this machine, its server in .server."""

    server: ThreadingHTTPServer

    def close(self) -> None:
        stop(self.server)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        self.close()
