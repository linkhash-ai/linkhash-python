"""x402's batch-settlement deposits, signed through a vault. A deposit pays the channels' contract, not the payee:
who it pays is in the channel's configuration. The SDK hands its signer only the transfer, so, installed once, the
SDK's deposit step records the channel's configuration and the deposit's random number as it makes them, and the
vault-backed signer sends both to the vault with the transfer.

Nothing else changes: the SDK makes the deposit, signs it with the signer it was given and sends it, as it would
without a vault. Pinned to the SDK's deposit step as this library knows it: install() refuses an SDK whose step isn't
that one, so an update breaks loudly, never by going around the vault.
"""

from __future__ import annotations

import contextvars
import functools
import inspect
from typing import TYPE_CHECKING, Any

from .._tempo_signing import SdkChanged

if TYPE_CHECKING:
    from x402.mechanisms.evm.batch_settlement.types import ChannelConfig
    from x402.schemas.payments import PaymentRequirements

_SEEN: contextvars.ContextVar[dict | None] = contextvars.ContextVar("provo_vault_deposit", default=None)
_EXPECTED = ["signer", "requirements", "channel_config", "deposit_amount", "max_claimable_amount", "voucher_signer"]
_MARK = "_provo_vault_deposits"


def install() -> None:
    """Have the SDK's batch-settlement deposit step record the channel's configuration and random number (once)."""
    try:
        from x402.mechanisms.evm.batch_settlement.client import eip3009, scheme
    except ImportError as e:
        raise SdkChanged("the x402 SDK's batch settlement isn't there: install x402's evm extra") from e
    if getattr(scheme, _MARK, False):
        return
    original, nonce = (
        getattr(scheme, "create_batch_settlement_eip3009_deposit_payload", None),
        getattr(eip3009, "create_nonce", None),
    )
    if original is None or nonce is None or list(inspect.signature(original).parameters) != _EXPECTED:
        raise SdkChanged(
            "the x402 SDK's batch-settlement deposit step has changed: this library can't send a vault what a "
            "deposit pays, so it won't pay batch settlement through a vault until it is updated"
        )

    @functools.wraps(original)
    def deposit(
        signer: Any, requirements: PaymentRequirements, channel_config: ChannelConfig, *args: Any, **kwargs: Any
    ) -> Any:
        token = _SEEN.set({"config": channel_config, "network": str(requirements.network)})
        try:
            return original(signer, requirements, channel_config, *args, **kwargs)
        finally:
            _SEEN.reset(token)

    @functools.wraps(nonce)
    def made_nonce() -> str:
        value = nonce()
        seen = _SEEN.get()
        if seen is not None and "salt" not in seen:  # the deposit's: the first made inside its step
            seen["salt"] = value
        return value

    scheme.create_batch_settlement_eip3009_deposit_payload = deposit
    eip3009.create_nonce = made_nonce
    setattr(scheme, _MARK, True)


def current() -> dict | None:
    """The deposit being signed, as its step made it: {"channelConfig", "salt", "channelId"}, or None outside one."""
    seen = _SEEN.get()
    if seen is None or "salt" not in seen:
        return None
    from x402.mechanisms.evm.batch_settlement.utils import compute_channel_id

    c = seen["config"]
    return {
        "channelConfig": {
            "payer": c.payer,
            "payerAuthorizer": c.payer_authorizer,
            "receiver": c.receiver,
            "receiverAuthorizer": c.receiver_authorizer,
            "token": c.token,
            "withdrawDelay": c.withdraw_delay,
            "salt": c.salt,
        },
        "salt": seen["salt"],
        "channelId": compute_channel_id(c, seen["network"]).lower(),
    }
