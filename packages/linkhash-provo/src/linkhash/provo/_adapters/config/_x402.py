"""The config's x402 section: each network, and its batch settlement."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from ._fields import _ASSET, _BATCH, _KEY_FORMS, _NETWORK, KINDS
from ._keys import _secret
from ._reading import _decimal, _list, _only_keys, _path
from ._records import _Asset, _Batch, _X402Network

if TYPE_CHECKING:
    pass


def _network(n: dict, i: int, base: Path, signers: dict) -> _X402Network:
    where = f"x402.networks[{i}]"
    _only_keys(n, _NETWORK, where)
    network = n.get("network")
    if not isinstance(network, str) or not network.partition(":")[2]:
        raise ValueError(f"{where}.network: its CAIP-2 id (eip155:84532, solana:…, tvm:-3)")
    kind = KINDS.get(network.split(":")[0])
    if kind is None:
        raise ValueError(f"{where}.network: {network}: x402 pays here on eip155 (EVM), solana and tvm (TON) networks")
    signer = signers.get(network)
    if signer is not None and "payer_key" in n:
        raise ValueError(f"{where}: payer_key, and a signer of yours for {network} (x402_signers): give one")
    if signer is None and "payer_key" not in n:
        raise ValueError(
            f"{where}.payer_key: the paying wallet's key, {_KEY_FORMS}; or leave it out and pass the network's "
            f'signer: setup(x402_signers={{"{network}": signer}})'
        )
    if "toncenter_api_key" in n and kind != "tvm":
        raise ValueError(f"{where}.toncenter_api_key: TON networks only")
    if "toncenter_url" in n and kind != "tvm":
        raise ValueError(f"{where}.toncenter_url: TON networks only")
    toncenter_url = None
    if "toncenter_url" in n:
        url = n["toncenter_url"]
        if not isinstance(url, str) or not url.startswith(("https://", "http://")):
            raise ValueError(f"{where}.toncenter_url: toncenter's v3 API, http(s), in place of toncenter's own")
        toncenter_url = url
    if "toncenter_api_key" in n and signer is not None and not getattr(signer, "takes_provider", False):
        raise ValueError(  # a vault's TON wallet takes it: the SDK's scheme reads the chain for it (takes_provider)
            f"{where}.toncenter_api_key: for the signer Provo makes from payer_key, or a vault's TON wallet; yours "
            "(x402_signers) reads the chain itself: leave it out"
        )
    rpc = n.get("rpc_url")
    if rpc is not None and (not isinstance(rpc, str) or not rpc):
        raise ValueError(f"{where}.rpc_url: its RPC URL")
    assets = []
    for j, a in enumerate(_list(n.get("assets"), f"{where}.assets")):
        at = f"{where}.assets[{j}]"
        _only_keys(a, _ASSET, at)
        address, symbol, decimals = a.get("address"), a.get("symbol"), a.get("decimals")
        if not isinstance(address, str) or not address or not isinstance(symbol, str) or not symbol:
            raise ValueError(f"{at}: address and symbol")
        if not isinstance(decimals, int) or isinstance(decimals, bool) or not 0 <= decimals <= 36:
            raise ValueError(f"{at}.decimals: a whole number, 0 to 36")
        cap = (
            _decimal(a["max_amount_per_payment"], f"{at}.max_amount_per_payment")
            if "max_amount_per_payment" in a
            else None
        )
        assets.append(_Asset(address, symbol, decimals, cap))
    batch = _batch(n["batch_settlement"], f"{where}.batch_settlement", kind, base) if "batch_settlement" in n else None
    key = _secret(n["payer_key"], f"{where}.payer_key", base, held=True) if signer is None else None
    toncenter = (
        _secret(n["toncenter_api_key"], f"{where}.toncenter_api_key", base, held=True)
        if "toncenter_api_key" in n
        else None
    )
    if kind == "tvm" and toncenter is None and signer is None:
        raise ValueError(f"{where}.toncenter_api_key: TON's signer reads the chain through toncenter, with your key")
    return _X402Network(network, kind, key, rpc, tuple(assets), toncenter, where, batch, signer, toncenter_url)


def _batch(value: object, where: str, kind: str, base: Path) -> _Batch:
    if kind != "evm":
        raise ValueError(f"{where}: EVM networks only (the x402 SDK's batch-settlement scheme is EVM's)")
    if not isinstance(value, dict):
        raise ValueError(f"{where}: an object ({{}} for the SDK's defaults)")
    _only_keys(value, _BATCH, where)
    multiplier = value.get("deposit_multiplier")
    if multiplier is not None and (not isinstance(multiplier, int) or isinstance(multiplier, bool) or multiplier < 3):
        raise ValueError(f"{where}.deposit_multiplier: a whole number, 3 or more (the SDK's rule)")
    salt = value.get("channel_salt")
    if salt is not None and (not isinstance(salt, str) or not re.fullmatch(r"0x[0-9a-fA-F]{64}", salt)):
        raise ValueError(f'{where}.channel_salt: 32 bytes, in hex ("0x" and 64 characters)')
    folder = value.get("storage_folder")
    storage = _path(folder, base, f"{where}.storage_folder") if "storage_folder" in value else None
    return _Batch(multiplier, salt, storage)
