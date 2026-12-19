"""The x402 SDK's TON client signer, with its key held behind the signer interface, by name.

A v5r1 wallet as the SDK's WalletV5R1MnemonicSigner makes it, with toncenter as its provider. Each message hash is
signed with the key's Ed25519, giving the signature the SDK makes with the same key.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from linkhash.core.signers import ED25519

if TYPE_CHECKING:
    from linkhash.core.signers import KeyedSigner
    from pytoniq_core.tlb.account import StateInit


class KeyedTvmWallet:
    def __init__(
        self,
        keys: KeyedSigner,
        ref: str,
        network: str,
        *,
        api_key: str | None = None,
        provider_base_url: str | None = None,
    ) -> None:
        from x402.mechanisms.tvm.codecs.w5 import address_from_state_init, build_w5r1_state_init, make_w5r1_wallet_id
        from x402.mechanisms.tvm.constants import (
            DEFAULT_TONCENTER_EMULATION_TIMEOUT_SECONDS,
            DEFAULT_TONCENTER_TIMEOUT_SECONDS,
            DEFAULT_W5R1_SUBWALLET_NUMBER,
            TVM_PROVIDER_TONCENTER,
        )

        self._keys, self._ref, self._network = keys, ref, network
        self.api_key, self.provider_base_url, self.provider = api_key, provider_base_url, TVM_PROVIDER_TONCENTER
        self.provider_timeout_seconds = DEFAULT_TONCENTER_TIMEOUT_SECONDS
        self.provider_emulation_timeout_seconds = DEFAULT_TONCENTER_EMULATION_TIMEOUT_SECONDS
        self._wallet_id = make_w5r1_wallet_id(network, workchain=0, subwallet_number=DEFAULT_W5R1_SUBWALLET_NUMBER)
        self._state_init = build_w5r1_state_init(keys.public_key_of(ref, ED25519), self._wallet_id)
        self._address = address_from_state_init(self._state_init, 0)

    @property
    def address(self) -> str:
        return self._address

    @property
    def network(self) -> str:
        return self._network

    @property
    def wallet_id(self) -> int:
        return self._wallet_id

    @property
    def state_init(self) -> StateInit:
        return self._state_init

    def sign_message(self, message: bytes) -> bytes:
        return self._keys.sign_with(self._ref, ED25519, bytes(message), {"use": "x402"})
