"""pympp's Tempo account, with its key held behind the signer interface, by name.

pytempo signs a transaction with the raw key it is given (`tx.sign(account.private_key)`). This account's
`private_key` is a `KeyedTempoKey`, a name rather than a key; the signing hook that `install_tempo_signing()` adds to
pytempo hands it the transaction to sign. The signature is the one eth_account makes with the same key.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from linkhash.core.signers import SECP256K1

if TYPE_CHECKING:
    from linkhash.core.signers import KeyedSigner
    from pytempo.models import TempoTransaction


def tempo_address(keys: KeyedSigner, ref: str) -> str:
    from eth_utils.address import to_checksum_address
    from eth_utils.crypto import keccak

    return to_checksum_address(keccak(keys.public_key_of(ref, SECP256K1))[-20:])


class KeyedTempoKey:
    """The stand-in a `KeyedTempoAccount` gives as its private key: a key's name.

    Only the installed signing hook knows what to do with it; anything that treats it as a raw key fails.
    """

    def __init__(self, keys: KeyedSigner, ref: str, address: str) -> None:
        self._keys, self._ref, self._address = keys, ref, address

    def __repr__(self) -> str:
        return f"KeyedTempoKey({self._ref!r})"

    def sign(self, tx: TempoTransaction) -> TempoTransaction:
        """Return the transaction signed as its sender with this key."""
        import attrs
        from pytempo.models import Signature, as_address

        digest = bytes(tx.get_signing_hash(for_fee_payer=False))
        signed = self._keys.sign_with(self._ref, SECP256K1, digest, {"use": "tempo"})
        r, s = int.from_bytes(signed[:32], "big"), int.from_bytes(signed[32:64], "big")
        signature = Signature(r=r, s=s, v=signed[64])
        return attrs.evolve(tx, sender_signature=signature, sender_address=as_address(self._address))


class KeyedTempoAccount:
    """pympp's Tempo account, signing with a secp256k1 key a `KeyedSigner` holds, as `tempo_account()` makes it.

    Args:
        keys: The signer that holds the key.
        ref: The key's name there.
    """

    def __init__(self, keys: KeyedSigner, ref: str) -> None:
        from ._tempo_signing import install_tempo_signing

        install_tempo_signing()  # so pytempo's signing accepts a key held by name
        self._keys, self._ref = keys, ref
        self._address = tempo_address(keys, ref)

    @property
    def address(self) -> str:
        """The account's address."""
        return self._address

    @property
    def private_key(self) -> KeyedTempoKey:
        """What pytempo is given to sign with: the held key, by name, never the key itself."""
        return KeyedTempoKey(self._keys, self._ref, self._address)

    def sign_hash(self, msg_hash: bytes) -> bytes:
        """Sign a hash and return r || s || v, with v 27 or 28, as `TempoAccount.sign_hash` does."""
        return self._keys.sign_with(self._ref, SECP256K1, bytes(msg_hash), {"use": "tempo"})
