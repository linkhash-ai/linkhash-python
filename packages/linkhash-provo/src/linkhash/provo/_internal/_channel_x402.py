"""x402 batch-settlement channels named by id.

The x402 SDK identifies a channel by payer, seller and salt, so each named channel has its own salt: `"new"` opens a
channel the seller hasn't seen, and an id reuses its salt. The SDK's channel context (balance and running total) is
kept in the channel's record and handed to a scheme made for each payment. An existing channel is never topped up:
its scheme doesn't deposit, and a payment it can't cover is refused before anything is signed.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, cast

from ._channels import Channel, too_little

if TYPE_CHECKING:
    from linkhash.core.signers import KeyedSigner
    from x402.mechanisms.evm.batch_settlement.client import BatchSettlementClientContext, BatchSettlementEvmScheme
    from x402.schemas.payments import PaymentRequirements

    from .config._records import _Batch, _X402Network

RAIL = "x402"
SCHEME = "batch-settlement"


class Context:
    """The SDK's channel storage for one payment, holding the one channel's context from its record."""

    def __init__(self, channel_id: str | None = None, saved: dict | None = None) -> None:
        self.channel_id, self.saved = channel_id, (dict(saved) if saved else None)

    def get(self, key: str) -> BatchSettlementClientContext | None:
        from x402.mechanisms.evm.batch_settlement.client import BatchSettlementClientContext

        if self.saved is None or key.lower() != self.channel_id:
            return None
        return BatchSettlementClientContext.from_dict(self.saved)

    def set(self, key: str, context: BatchSettlementClientContext) -> None:
        if self.channel_id is None:
            self.channel_id = key.lower()
        if key.lower() == self.channel_id:
            self.saved = context.to_dict()

    def delete(self, key: str) -> None:
        if key.lower() == self.channel_id:
            self.saved = None


class Naming:
    """Answers x402's before-payment hook for the channel in flight: None to pay the seller's terms, else why not."""

    def __init__(self, schemes: dict, context: Context, cited: Channel | None) -> None:
        self.schemes, self.context, self.cited = schemes, context, cited
        self.why: str | None = None

    def refused(self, req: PaymentRequirements) -> str | None:
        from x402.mechanisms.evm.batch_settlement.utils import compute_channel_id

        chosen = on(self.schemes, str(req.network))
        if req.scheme != SCHEME or chosen is None:
            return f"the seller asks {req.scheme} on {req.network}: a channel here pays by batch settlement"
        if self.cited is None:
            return None
        config = chosen.build_channel_config(req)
        if compute_channel_id(config, str(req.network)).lower() != self.cited.id:
            return f"channel {self.cited.id}: the seller's terms name another channel now (another receiver or token)"
        if int(req.amount) > left(self.context):
            return too_little(self.cited.id, left(self.context), int(req.amount))
        return None


def left(context: Context) -> int:
    """Return what is left of the channel's deposit, in atomic units: its balance less its running total."""
    saved = context.saved or {}
    return int(saved.get("balance") or 0) - int(saved.get("chargedCumulativeAmount") or 0)


def matches(pattern: str, network: str) -> bool:
    """Return whether a config's network (a CAIP-2 id, or a pattern such as `"eip155:*"`) names this one."""
    return pattern == network or (pattern.endswith(":*") and network.split(":", 1)[0] == pattern[:-2])


def on[T](by_network: dict[str, T], network: str) -> T | None:
    """Return the entry for this network in `by_network`: its own, else its family pattern's."""
    if network in by_network:
        return by_network[network]
    return next((v for k, v in by_network.items() if matches(k, network)), None)


def new_salt() -> str:
    return "0x" + os.urandom(32).hex()


def scheme(
    network: _X402Network, keys: KeyedSigner, salt: str, context: Context, *, cited: bool
) -> BatchSettlementEvmScheme:
    """Return the SDK's batch-settlement scheme for one payment through the channel `salt` names.

    It signs with the network's key in `keys` and uses the record's context. For an existing channel (`cited`), it
    never deposits.
    """
    from x402.mechanisms.evm.batch_settlement.client import BatchSettlementDepositPolicy, BatchSettlementEvmScheme
    from x402.mechanisms.evm.batch_settlement.client.config import BatchSettlementEvmSchemeOptions

    from .setting_up._clients import _signer

    b = cast("_Batch", network.batch)  # a network with its batch_settlement: no other is given
    policy = BatchSettlementDepositPolicy(deposit_multiplier=b.deposit_multiplier) if b.deposit_multiplier else None
    options = BatchSettlementEvmSchemeOptions(
        deposit_policy=policy,
        storage=context,
        salt=salt,
        rpc_url=network.rpc,
        deposit_strategy=(lambda _: False) if cited else None,
    )
    return BatchSettlementEvmScheme(_signer(network, keys), options)


def made(url: str, seller: str, salts: dict, context: Context, receipts: list[dict]) -> Channel | None:
    """Return a new channel's record from the payment that opened it, or None when none opened."""
    mine = [r for r in receipts if (r.get("railDetail") or {}).get("scheme") == SCHEME]
    channel_id = context.channel_id or next(
        (str(r["railDetail"]["channelId"]).lower() for r in mine if r["railDetail"].get("channelId")), None
    )
    if channel_id is None or not mine:
        return None
    network = str(mine[0]["railDetail"].get("network"))
    record = Channel(
        id=channel_id,
        rail=RAIL,
        network=network,
        seller=seller,
        url=url,
        detail={"salt": on(salts, network), "context": context.saved},
    )
    record.deposit = deposit_of(receipts)
    return record


def deposit_of(receipts: list[dict]) -> dict | None:
    """Return the receipt, among a payment's, that escrowed the deposit."""
    return next(
        (
            r
            for r in receipts
            if r["outcome"]["status"] == "escrowed" and (r.get("railDetail") or {}).get("channelAction") == "deposit"
        ),
        None,
    )
