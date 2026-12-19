"""Every key `setup()` pays with, behind one signer interface (`linkhash.core.signers`).

The config's own key material is kept in a `LocalSigner` in this process's memory. A key the config names as
`{"signer": "<ref>"}` is held by the signer given to `setup(keyed_signer=...)`, under that name. Each rail signs by
the key's name here, never with the key itself:

    "receipt"                   the receipt key
    "x402:<network>"            a network's payer key (EVM and Tempo secp256k1, Solana and TON Ed25519)
    "tempo:<chain id>"          an MPP Tempo method's payer key
    "x402:<network>:toncenter"  TON Center's API key for a TON network's wallet (a secret)
"""

from __future__ import annotations

from linkhash.core.signers import KeyedSigner, SignerRefused
from linkhash.core.signing import LocalSigner

RECEIPT = LocalSigner.RECEIPT


def x402_ref(network: str) -> str:
    return f"x402:{network}"


def tempo_ref(chain_id: int) -> str:
    return f"tempo:{chain_id}"


def toncenter_ref(network: str) -> str:
    """Return the name of toncenter's API key for a TON network's wallet, which the ring holds as a secret."""
    return f"x402:{network}:toncenter"


class Held:
    """A key the config names as `{"signer": "<ref>"}`, held by the signer given to `setup(keyed_signer=...)`."""

    def __init__(self, ref: str) -> None:
        self.ref = ref

    def __repr__(self) -> str:
        return f"Held({self.ref!r})"


class KeyRing:
    """The keys a `Rails` signs with, by name: the config's own in `local`, and those held by `given`.

    Args:
        local: The config's own keys.
        given: The signer given to `setup(keyed_signer=...)`.
        named: For keys held by `given`, each key's name here mapped to its name there.
    """

    def __init__(
        self, local: LocalSigner | None, given: KeyedSigner | None = None, named: dict[str, str] | None = None
    ) -> None:
        self._local, self._given, self._named = local, given, dict(named or {})
        if self._named and given is None:
            raise ValueError(
                'a key named {"signer": …} in the config is held by the signer given as setup(keyed_signer=…)'
            )
        held = [s.backend for s in (local, given) if s is not None]
        self.backend = "+".join(sorted(set(held))) or "none"

    def where(self, ref: str) -> tuple[KeyedSigner, str]:
        """Return the signer that holds a key and the key's name there."""
        signer = self._given if ref in self._named else self._local
        if signer is None:
            raise SignerRefused(f"no key {ref!r} is held for these rails")
        return signer, self._named.get(ref, ref)

    def backend_of(self, ref: str) -> str:
        signer, name = self.where(ref)
        return signer.backend_of(name)

    def public_key_of(self, ref: str, curve: str) -> bytes:
        signer, name = self.where(ref)
        return signer.public_key_of(name, curve)

    def sign_with(self, ref: str, curve: str, data: bytes, context: dict) -> bytes:
        signer, name = self.where(ref)
        return signer.sign_with(name, curve, data, context)

    def secret(self, ref: str) -> str:
        signer, name = self.where(ref)
        return signer.secret(name)
