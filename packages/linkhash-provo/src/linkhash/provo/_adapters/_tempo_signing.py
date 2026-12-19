"""Extend pytempo's transaction signing to keys that aren't raw private keys.

pympp signs a Tempo transaction itself, with the account's raw key, and offers no signer hook. So
`install_tempo_signing()` replaces one method of pytempo, `TempoTransaction.sign`, for the whole process: the
replacement takes a key held behind the signer interface, by name, and a `TempoKey` that signs the transaction itself,
and hands a raw key to pytempo's own method as before. With a checking vault, a transaction signed in this process is
checked by the vault before pympp sends it.

It is installed once, the first time a Tempo account that needs it is made, and is idempotent. It refuses a signing
method whose parameters it doesn't recognize, so an SDK update fails loudly instead of bypassing a key's own signing.
"""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from linkhash.core.errors import LinkHashError

from ._keyed_tempo import KeyedTempoKey
from .block._state import current

if TYPE_CHECKING:
    from pytempo.models import TempoTransaction

_EXPECTED = ["self", "private_key", "for_fee_payer"]
_MARK = "_provo_signing"


class SdkChanged(LinkHashError, RuntimeError):
    """Raised when a payment SDK step that Provo hooks into isn't the version it knows.

    For example, if pytempo's signing method changes, a key that isn't a raw key can't sign on Tempo until Provo is
    updated. The message names the SDK and the step.
    """


@runtime_checkable
class TempoKey(Protocol):
    """A key given to pytempo in place of a raw key, which signs the transaction itself (a vault's, for example)."""

    def sign_tempo(self, tx: TempoTransaction) -> TempoTransaction:
        """Sign a Tempo transaction. The result is sent as returned.

        Args:
            tx: The transaction to sign.

        Returns:
            The signed transaction.
        """
        ...


def install_tempo_signing() -> None:
    """Replace pytempo's `TempoTransaction.sign`, once per process, so it accepts held keys and `TempoKey`s.

    The replacement signs a raw key's transaction with pytempo's own method, unchanged; a key held behind the signer
    interface signs through that interface; a `TempoKey` signs the transaction itself. Then, inside a payment block
    whose rail was attached with a checking vault, the vault checks what was signed before pympp sends it. Calling
    it again does nothing. The library calls it when a Tempo account that needs it is made.

    Raises:
        SdkChanged: pytempo is missing, or its signing method isn't the one Provo knows.
    """
    try:
        from pytempo import models
    except ImportError as e:
        raise SdkChanged("pytempo isn't there: install pympp's tempo extra") from e
    tx_class = models.TempoTransaction
    if getattr(tx_class, _MARK, False):
        return
    original = getattr(tx_class, "sign", None)
    if original is None or list(inspect.signature(original).parameters) != _EXPECTED:
        raise SdkChanged(
            "pytempo's signing step has changed: this library can't sign a Tempo transaction with a key held "
            "elsewhere, so it won't pay on Tempo with one until it is updated"
        )

    def sign(
        self: TempoTransaction, private_key: str | KeyedTempoKey | TempoKey, for_fee_payer: bool = False
    ) -> TempoTransaction:
        if for_fee_payer:  # the facilitator's sponsor signature, not the payer's
            return original(self, private_key, for_fee_payer=True)
        if isinstance(private_key, KeyedTempoKey):  # a key held behind the signer interface, signed by name
            signed = private_key.sign(self)
        elif isinstance(private_key, TempoKey):  # signs (and has it checked) itself; sent as returned
            return private_key.sign_tempo(self)
        else:
            signed = original(self, private_key, for_fee_payer=False)
        vault = found.tempo_vault if (found := current()) is not None else None
        if vault is not None:  # signed here, so the vault checks it before it is sent
            vault.check_tempo(signed)
        return signed

    sign.__doc__ = original.__doc__
    tx_class.sign = sign
    setattr(tx_class, _MARK, True)
