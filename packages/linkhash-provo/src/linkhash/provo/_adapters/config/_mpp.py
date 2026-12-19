"""The config's mpp section: each Tempo chain, and its session."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from .._key_ring import Held
from ._fields import _KEY_FORMS, _SESSION, _TEMPO
from ._keys import _secret
from ._reading import _decimal, _only_keys
from ._records import _Session, _Tempo

if TYPE_CHECKING:
    pass


def _tempo(t: dict, i: int, base: Path, keyless: bool = False) -> _Tempo:
    """Read one `mpp.tempo` entry. With `keyless`, a vault holds the paying key, so the entry names none."""
    where = f"mpp.tempo[{i}]"
    _only_keys(t, _TEMPO, where)
    chain_id, currency = t.get("chain_id"), t.get("token_address")
    if not isinstance(chain_id, int) or isinstance(chain_id, bool) or chain_id <= 0:
        raise ValueError(f"{where}.chain_id: Tempo's chain id (42431 for its testnet)")
    if not isinstance(currency, str) or not currency:
        raise ValueError(f"{where}.token_address: the token's contract address")
    decimals = t.get("decimals", 6)
    if not isinstance(decimals, int) or isinstance(decimals, bool) or not 0 <= decimals <= 36:
        raise ValueError(f"{where}.decimals: a whole number, 0 to 36")
    symbol, rpc = t.get("symbol"), t.get("rpc_url")
    if symbol is not None and (not isinstance(symbol, str) or not symbol):
        raise ValueError(f"{where}.symbol: the token's symbol")
    if rpc is not None and (not isinstance(rpc, str) or not rpc):
        raise ValueError(f"{where}.rpc_url: its RPC URL")
    cap = (
        _decimal(t["max_amount_per_payment"], f"{where}.max_amount_per_payment")
        if "max_amount_per_payment" in t
        else None
    )
    session = _session(t["session"], f"{where}.session") if "session" in t else None
    if keyless:
        if "payer_key" in t:
            raise ValueError(f"{where}.payer_key: the vault holds the paying key, so the entry names none")
        return _Tempo(chain_id, None, currency, decimals, symbol, cap, rpc, where, session)
    if "payer_key" not in t:
        raise ValueError(
            f"{where}.payer_key: the paying wallet's key, {_KEY_FORMS}; or pay through a vault "
            "(setup(vault=provo.vault(url=…)))"
        )
    key = _secret(t["payer_key"], f"{where}.payer_key", base, held=True)
    if not isinstance(key, (str, Held)):
        raise ValueError(f"{where}.payer_key: a hex private key")
    return _Tempo(chain_id, key, currency, decimals, symbol, cap, rpc, where, session)


def _session(value: object, where: str) -> _Session:
    if not isinstance(value, dict):
        raise ValueError(f"{where}: an object, with max_deposit")
    _only_keys(value, _SESSION, where)
    if "max_deposit" not in value:
        raise ValueError(f'{where}.max_deposit: the most a session locks up in escrow, in the token, as a string ("1")')
    deposit = _decimal(value["max_deposit"], f"{where}.max_deposit")
    top_up = _decimal(value["top_up_amount"], f"{where}.top_up_amount") if "top_up_amount" in value else None
    return _Session(deposit, top_up)
