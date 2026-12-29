"""What every part of the x402 rail shares: the `railDetail` keys it may write, and small helpers."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, cast

from ..._internal.block._refusing import unknown
from ...spec.outcome import ErrorCode, Outcome, Stage

if TYPE_CHECKING:
    import httpx
    import requests
    from x402.schemas import PaymentRequirements, PaymentRequirementsV1

type Requirements = PaymentRequirements | PaymentRequirementsV1  # what a seller asks: x402 v2's, or v1's
type HttpResponse = httpx.Response | requests.Response  # the paid request's reply, async or sync

log = logging.getLogger("linkhash.provo")


def caip2(network: str | None) -> str | None:
    """Return a network's CAIP-2 id, as `X402Config.rpc` is keyed.

    x402 v1 names networks such as `"base-sepolia"` or `"solana-devnet"`; these are mapped with the SDK's own tables.
    Any other network is returned as it is.

    Args:
        network: The network's name, as a receipt or the SDK gives it.

    Returns:
        The CAIP-2 id, for example `"eip155:84532"`.
    """
    if not isinstance(network, str) or ":" in network:
        return network
    try:
        from x402.mechanisms.evm.v1.constants import V1_NETWORK_CHAIN_IDS
        from x402.mechanisms.svm.constants import V1_TO_V2_NETWORK_MAP
    except ImportError:  # pragma: no cover - the SDK pays every x402 receipt
        return network
    if network in V1_NETWORK_CHAIN_IDS:
        return f"eip155:{V1_NETWORK_CHAIN_IDS[network]}"
    return V1_TO_V2_NETWORK_MAP.get(network, network)


# What a receipt may carry from x402 in railDetail; anything else is dropped. The lookup keys (transferMethod through
# amountAtomic) identify the signed payment on its chain, so resolve() can find it from the receipt alone. None is
# secret: a nonce is spent once, on chain. resolvesReceiptId and resolvesVia are on a receipt that resolves an
# earlier open one.
RAIL_DETAIL_KEYS = frozenset(
    {
        "rail",
        "facilitator",
        "scheme",
        "network",
        "asset",
        "payTo",
        "payer",
        "invalidReason",
        "errorReason",
        "sellerError",
        "afterSettleAborted",
        "sdkSpendControls",
        "refusedBy",
        "transferMethod",
        "nonce",
        "validBefore",
        "deadline",
        "tonBodyHash",
        "payerSignature",
        "recentBlockhash",
        "amountAtomic",
        "resolvesReceiptId",
        "resolvesVia",
        # batch settlement (a payment channel): the channel, each step's evidence, what the chain later said
        "channelId",
        "channelAction",
        "escrow",
        "chainId",
        "payerAuthorizer",
        "receiver",
        "depositMethod",
        "cumulativeAmount",
        "voucherSignature",
        "acceptedCumulative",
        "chargedAmount",
        "txHash",
        "settledTotal",
        "logIndex",
    }
)


# What a settlement answer may say on the receipt. Its other members are left out: the receipt's own, such as the
# channel or the receipt it resolves, are never the seller's to write.
ANSWER_KEYS = frozenset(
    {
        "payer",
        "invalidReason",
        "invalidMessage",
        "errorReason",
        "errorMessage",
        "afterSettleAborted",
        "isValid",
        "success",
        "transaction",
        "amount",
        "extra",
        "extensions",
        "extensionResponses",
    }
)


DEBUG_DETAIL_KEYS = frozenset(
    {
        "invalidMessage",
        "errorMessage",
        "isValid",
        "success",
        "transaction",
        "amount",
        "maxTimeoutSeconds",
        "extra",
        "extensions",
        "extensionResponses",
    }
)


def _unknown(code: ErrorCode, stage: Stage, message: str, tx: str | None = None) -> Outcome:
    """Return a `settlement_unknown` outcome: sent, but the result can't be told yet."""
    return unknown(code, stage, message, tx)


def _atomic(req: Requirements) -> int:
    """The requirement's amount in atomic units (v1: max_amount_required; v2: amount)."""
    if hasattr(req, "max_amount_required"):
        return int(cast("PaymentRequirementsV1", req).max_amount_required)
    return int(cast("PaymentRequirements", req).amount)


def token(asset: str, network: str, assets: dict) -> tuple[str, int | None]:
    """Return a token's `(symbol, decimals)`: from `assets`, else the SDK's tables, else `(address, None)`."""
    if asset.lower() in assets:
        return assets[asset.lower()]
    try:
        if network.startswith("tvm:"):
            from x402.mechanisms.tvm.default_assets import find_default_asset
        elif "solana" in network:
            from x402.mechanisms.svm.default_assets import find_default_asset
        else:
            from x402.mechanisms.evm.default_assets import find_default_asset
        info = find_default_asset(asset, network)
    except Exception:
        info = None
    return (info["symbol"], info["decimals"]) if info else (asset, None)


def _from_settle(d: dict) -> dict:
    keys = {"error_reason": "errorReason", "error_message": "errorMessage"}
    return {keys.get(k, k): v for k, v in d.items()}
