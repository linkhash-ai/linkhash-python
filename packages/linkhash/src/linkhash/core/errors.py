"""The base class of every error the LinkHash libraries define, so a caller can catch them all at once.

    try:
        provo.pay(...)
    except LinkHashError:
        ...

Many errors also subclass a built-in exception such as ValueError or RuntimeError, so code that catches those keeps
working. A wrong argument is a plain TypeError or ValueError, as anywhere in Python: it is a mistake in the calling
code, not an outcome to handle.
"""

from __future__ import annotations

__all__ = [
    "EngineUnavailable",
    "IntegrationError",
    "LinkHashError",
    "PolicyServiceError",
]


class LinkHashError(Exception):
    """The base of every error raised by linkhash, linkhash-provo and provo-sdk-check."""


class PolicyServiceError(LinkHashError, RuntimeError):
    """Raised when a hosted service, such as a policy engine or a vault, fails a request.

    The service couldn't be reached, refused the request, or sent an answer that doesn't check. It is also a
    `RuntimeError`, as is each error below.
    """


class EngineUnavailable(PolicyServiceError):
    """Raised when a policy engine couldn't answer: it was unreachable, timed out, rate limited the call, or failed.

    Nothing was decided, so ask again with the same idempotency key. A policy engine of your own may raise it too.
    """


class IntegrationError(PolicyServiceError):
    """Raised when a hosted service turns a request away because of how this agent is set up.

    Nothing was decided. Fix the agent's configuration before trying again.

    Args:
        message: What went wrong.
        code: The service's own code for the reason, if it gave one. Kept as the `code` attribute.
    """

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code
