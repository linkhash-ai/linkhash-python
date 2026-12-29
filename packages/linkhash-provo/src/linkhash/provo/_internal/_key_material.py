"""Read a config's key material into the 32 private bytes a `LocalSigner` holds.

Accepts an EVM or Tempo key in hex, a Solana keypair (base58, a JSON array, or a keypair file read as a list), and a
TON mnemonic or private key. An error says what the key isn't, never what it is.
"""

from __future__ import annotations

from ._install import pip


def evm_key(key: object, where: str) -> bytes:
    """Return an EVM (or Tempo) private key's bytes, from its hex."""
    try:
        made = bytes.fromhex(str(key).removeprefix("0x"))
    except ValueError:
        made = b""
    if len(made) != 32:
        raise ValueError(f"{where}: it isn't an EVM payer's key (32 bytes, in hex)")
    return made


def svm_key(key: str | list[int], where: str) -> bytes:
    """Return a Solana keypair's Ed25519 seed (its first 32 bytes)."""
    try:
        from solders.keypair import Keypair
    except ImportError as e:
        raise ImportError(f"{where} needs the x402 SDK's svm: {pip('x402', 'svm')}") from e
    try:
        if isinstance(key, list):
            keypair = Keypair.from_bytes(bytes(key))
        else:
            keypair = Keypair.from_json(key) if key.startswith("[") else Keypair.from_base58_string(key)
    except Exception:
        raise ValueError(f"{where}: it isn't a Solana payer's key") from None
    return bytes(keypair.secret())


def tvm_key(key: str, network: str, where: str) -> bytes:
    """Return a TON wallet's Ed25519 seed, from its mnemonic or private key, as the x402 SDK derives the wallet.

    A mnemonic is checked first, as TON's wallets check theirs: the SDK would derive a wallet from any words, so a
    word mistyped would pay from another, empty wallet."""
    try:
        from x402.mechanisms.tvm.signers import WalletV5R1Config
    except ImportError as e:
        raise ImportError(f"{where} needs the x402 SDK's tvm: {pip('x402', 'tvm')}") from e
    words = key.split() if isinstance(key, str) else []
    try:
        if len(words) > 1:
            from pytoniq_core.crypto.keys import mnemonic_is_valid

            if not mnemonic_is_valid(words):  # a word mistyped would derive another wallet, never this one
                raise ValueError
            secret = WalletV5R1Config.from_mnemonic(network, words).secret_key
        else:
            secret = WalletV5R1Config.from_private_key(network, key).secret_key
    except Exception:
        raise ValueError(f"{where}: it isn't a TON payer's key") from None
    return bytes(secret[:32])
