"""Stopping the tests' HTTP stand-ins. A server's shutdown() only ends its loop: its listening socket stays open
until the garbage collector closes it (with a ResourceWarning), and the port stays taken until then. stop() does
both. A stand-in that keeps its server in .server is Served: close() it when done, or use it in a with-block."""

from http.server import ThreadingHTTPServer
from types import TracebackType
from typing import Self


def stop(server: ThreadingHTTPServer) -> None:
    """End the server's loop and close its listening socket."""
    server.shutdown()
    server.server_close()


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
