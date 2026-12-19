"""The default way personal values go into receipts: `PlainPersonal`.

A purpose is hashed with plain SHA-256. A short purpose can be guessed from a plain hash; `SaltedPersonal` prevents
that. An AP2 mandate is written inside the receipt, where it stays for everyone the receipt is shown to, so a
warning says so once per process.
"""

from __future__ import annotations

import hashlib
import logging
import threading
from typing import TYPE_CHECKING

from .personal import MANDATE, PURPOSE

if TYPE_CHECKING:
    from linkhash.core.signing import RecordSigner

__all__ = [
    "MANDATE_WARNING",
    "PlainPersonal",
]

log = logging.getLogger("linkhash.provo")
MANDATE_WARNING = (
    "a receipt carries an AP2 mandate inside its hash (intent.mandate): it may hold personal data, and inside the "
    "hash it stays for good, for everyone the receipt is shown to. To keep it beside the receipt instead, give "
    "setup(personal=provo.SaltedPersonal()) or your own implementation (docs/mandates.md)"
)
_warned = threading.Event()  # the mandate warning, said once per process


class PlainPersonal:
    """The default for personal values: a purpose hashed plainly, a mandate inside the receipt.

    The purpose hash is `"sha256:" + hex(SHA-256(purpose as UTF-8))`. Nothing is kept beside the receipt. A mandate
    is written to `intent.mandate`, and a warning says so once per process.

    Args:
        raw: Whether to write the purpose as given too, as `intent.purpose`.
    """

    def __init__(self, raw: bool = False) -> None:
        self.raw = raw

    @staticmethod
    def hash(purpose: str) -> str:
        """Return the `purposeHash` a receipt carries for a purpose.

        Args:
            purpose: The purpose as given.
        """
        return "sha256:" + hashlib.sha256(purpose.encode("utf-8")).hexdigest()

    def kept(
        self, kind: str, value: str, signer: RecordSigner, *, idempotency_key: str
    ) -> tuple[dict, dict | str | None]:
        """Return the receipt's fields for a value, and None to keep beside it. See `Personal.kept`.

        Args:
            kind: "purpose" or "mandate".
            value: The value as given.
            signer: The receipt signer (unused here).
            idempotency_key: The payment's idempotency key (unused here).

        Raises:
            ValueError: `kind` is neither.
        """
        if kind == MANDATE:
            if not _warned.is_set():
                _warned.set()
                log.warning(MANDATE_WARNING)
            return {"mandate": value}, None
        if kind != PURPOSE:
            raise ValueError(f"PlainPersonal keeps a purpose or a mandate, not {kind!r}")
        fields = {"purposeHash": self.hash(value)}
        if self.raw:
            fields["purpose"] = value
        return fields, None
