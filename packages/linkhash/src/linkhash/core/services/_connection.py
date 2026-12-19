"""What the engine's and the vault's clients send through: an agent's own `Instance`, or something that sends for it in
its place, with the same calls."""

from __future__ import annotations

from typing import Any, Protocol


class EngineConnection(Protocol):
    """What sends an agent's requests to a policy engine, and proves them its own to a vault."""

    @property
    def fingerprint(self) -> str:
        """The key the requests are signed with, as the engine names it."""
        ...

    @property
    def identity(self) -> dict:
        """Who the engine says is asking: enrolled first if need be."""
        ...

    @property
    def last_identity(self) -> dict | None:
        """The identity as last known, without asking the engine; None before the first."""
        ...

    def request(
        self, method: str, path: str, body: dict | None = None, patient: bool | float = False
    ) -> tuple[int, dict | None]:
        """Send the engine a signed request, and return `(status, answer)`.

        Args:
            method: The HTTP method.
            path: The path, with its query.
            body: The JSON body, or None.
            patient: The engine may hold the call for a person's answer: for that many seconds, or for True, as long
                as it holds any (`PATIENT_SECONDS` is waited).
        """
        ...

    def read(self, path: str) -> tuple[int, Any]:
        """Return `(status, answer)` of a GET the engine answers anyone.

        Args:
            path: The path.
        """
        ...

    def proof_headers(self, method: str, path: str, data: bytes) -> dict:
        """Return what proves a request to a vault is the agent's.

        Args:
            method: The HTTP method.
            path: The path, with its query.
            data: The body's bytes.
        """
        ...
