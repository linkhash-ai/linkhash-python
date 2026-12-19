"""The x402 SDK's Solana client signer, with its key held behind the signer interface, by name.

Offers what the SDK's KeypairSigner does (`address`, `keypair`, `sign_transaction`). Each signature is the same
Ed25519 signature a solders Keypair makes with the same key.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from linkhash.core.signers import ED25519

if TYPE_CHECKING:
    from linkhash.core.signers import KeyedSigner
    from solders.pubkey import Pubkey
    from solders.signature import Signature
    from solders.transaction import VersionedTransaction


class _KeyedKeypair:
    def __init__(self, keys: KeyedSigner, ref: str) -> None:
        self._keys, self._ref = keys, ref

    def pubkey(self) -> Pubkey:
        from solders.pubkey import Pubkey

        return Pubkey.from_bytes(self._keys.public_key_of(self._ref, ED25519))

    def sign_message(self, message: bytes) -> Signature:
        from solders.signature import Signature

        return Signature.from_bytes(self._keys.sign_with(self._ref, ED25519, bytes(message), {"use": "x402"}))


class KeyedSvmWallet:
    def __init__(self, keys: KeyedSigner, ref: str) -> None:
        self._keypair = _KeyedKeypair(keys, ref)

    @property
    def address(self) -> str:
        return str(self._keypair.pubkey())

    @property
    def keypair(self) -> _KeyedKeypair:
        return self._keypair

    def sign_transaction(self, tx: VersionedTransaction) -> VersionedTransaction:
        """Return the transaction with this key's signature in its slot among the message's signers."""
        from solders.message import to_bytes_versioned
        from solders.transaction import VersionedTransaction

        signature = self._keypair.sign_message(to_bytes_versioned(tx.message))
        signatures = list(tx.signatures)
        signatures[list(tx.message.account_keys).index(self._keypair.pubkey())] = signature
        return VersionedTransaction.populate(tx.message, signatures)
