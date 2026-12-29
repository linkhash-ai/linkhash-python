"""Payment SDK signers backed by a `KeyedSigner`, so a key held in a KMS pays as a key in a file does.

`setup()` pays every rail through these, and your own clients can take them too. Each signs exactly the bytes the
SDK's own signer would with the same key.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .config._fields import KINDS

if TYPE_CHECKING:
    from linkhash.core.keyed_records import KeyedRecordSigner
    from linkhash.core.signers import KeyedSigner

    from ._keyed_tempo import KeyedTempoAccount


def x402_signer(
    keyed_signer: KeyedSigner,
    ref: str,
    network: str,
    *,
    rpc_url: str | None = None,
    toncenter_api_key: str | None = None,
    toncenter_url: str | None = None,
) -> Any:
    """Return the x402 SDK's signer for a network's family (EVM, Solana or TON), backed by a held key.

    Args:
        keyed_signer: The signer that holds the key: a `LocalSigner`, `rails.keyed_signer`, or a KMS's.
        ref: The key's name there.
        network: The CAIP-2 network id, such as `"eip155:84532"`.
        rpc_url: EVM only: an RPC URL, so the signer can also read the chain (Permit2 and EIP-2612 need it).
        toncenter_api_key: TON only: your toncenter key.
        toncenter_url: TON only: toncenter's base URL.

    Returns:
        A signer of the type the x402 SDK takes for that family.

    Raises:
        ValueError: The network's family isn't one x402 signs on.
    """
    kind = KINDS.get(network.split(":")[0])
    if kind == "evm":
        from ._keyed_evm import KeyedEvmAccount, KeyedEvmAccountWithRpc

        return KeyedEvmAccountWithRpc(keyed_signer, ref, rpc_url) if rpc_url else KeyedEvmAccount(keyed_signer, ref)
    if kind == "svm":
        from ._keyed_svm import KeyedSvmWallet

        return KeyedSvmWallet(keyed_signer, ref)
    if kind == "tvm":
        from ._keyed_tvm import KeyedTvmWallet

        base = toncenter_url.removesuffix("/").removesuffix("/api/v3") if toncenter_url else None  # as the SDK wants it
        return KeyedTvmWallet(keyed_signer, ref, network, api_key=toncenter_api_key, provider_base_url=base)
    raise ValueError(f"{network}: x402 signs on {', '.join(f'{k}:…' for k in KINDS)}")


def tempo_account(keyed_signer: KeyedSigner, ref: str) -> KeyedTempoAccount:
    """Return a pympp Tempo account, for MPP charges and sessions, backed by a held key.

    Args:
        keyed_signer: The signer that holds the key.
        ref: The key's name there.
    """
    from ._keyed_tempo import KeyedTempoAccount

    return KeyedTempoAccount(keyed_signer, ref)


def receipt_signer(keyed_signer: KeyedSigner, ref: str) -> KeyedRecordSigner:
    """Return a receipt signer (a `RecordSigner`) backed by a held Ed25519 key.

    Each signature is asked for with `{"use": "receipt"}`, so a holder can allow the key for receipts only.

    Args:
        keyed_signer: The signer that holds the key.
        ref: The key's name there.
    """
    from linkhash.core.keyed_records import record_signer

    return record_signer(keyed_signer, ref, use="receipt")
