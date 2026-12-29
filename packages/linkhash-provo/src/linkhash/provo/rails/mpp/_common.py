"""Shared by the MPP rail's modules: its constants, the tokens it can read, and the `railDetail` keys it writes."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ..._internal.block._receipts import iso_decimals, money
from ..._internal.block._refusing import unknown
from ...spec.models import UNREADABLE_PRICE, holdable
from ...spec.outcome import ErrorCode, Outcome, Stage

if TYPE_CHECKING:
    from types import SimpleNamespace

    from mpp import Challenge

log = logging.getLogger("linkhash.provo")

# a challenge as the rail reads one: pympp's, or its fields rebuilt from a credential's echo or a receipt
type ChallengeLike = Challenge | SimpleNamespace


RAIL = "mpp"


RAIL_DETAIL_KEYS = frozenset(
    {
        "rail",
        "method",
        "intent",
        "challengeId",
        "challengeFormat",
        "realm",
        "currency",
        "recipient",
        "chainId",
        "networkId",
        "amountAtomic",
        "mode",
        "txHash",
        "transferMethod",
        "payer",
        "nonce",
        "validBefore",
        "network",
        "asset",
        "payTo",
        "receiptMethod",
        "problemType",
        "refusedBy",
        "resolvesReceiptId",
        "resolvesVia",
        # sessions (Tempo payment channels): the channel, each step's evidence, what the chain later said
        "channelId",
        "sessionAction",
        "escrow",
        "authorizedSigner",
        "cumulativeAmount",
        "voucherSignature",
        "acceptedCumulative",
        "spent",
        "settledTotal",
        "logIndex",
    }
)


DEBUG_DETAIL_KEYS = frozenset({"problemDetail", "errorMessage"})

# Tempo's credential types, as railDetail.mode, in pympp's names: push (the payer broadcast the transfer and sent its
# hash), pull (a signed transaction, which the seller broadcasts), proof (a zero-amount challenge's, no transfer)
MODES = {"hash": "push", "transaction": "pull", "proof": "proof"}


# TIP-20 stablecoins on Tempo (6 decimals), as pympp 0.22.0 names them.
TEMPO_TOKENS = {
    "0x20c0000000000000000000000000000000000000": ("pathUSD", 6),
    "0x20c000000000000000000000b9537d11c60e8b50": ("USDC", 6),
    "0x20c0000000000000000000006a37da5c996874be": ("OUSD", 6),
    "0x20c000000000000000000000f37de3740adec032": ("MACH", 6),
}


# EIP-3009 tokens pympp's evm method pays, as pympp 0.22's mpp.methods.evm.assets names
# them (Provo reads decimals from here, never from the seller's challenge).
EVM_TOKENS = {
    "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913": ("USDC", 6),  # Base
    "0x036cbd53842c5426634e7929541ec2318f3dcf7e": ("USDC", 6),  # Base Sepolia
    "0xceba9300f2b948710d2653dd7b07f33a8b32118c": ("USDC", 6),  # Celo
    "0x48065fbbe25f71c9282ddf5e1cd6d6a887483d5e": ("USDT", 6),  # Celo
    "0x01c5c0122039549ad1493b8220cabedd739bc44e": ("USDC", 6),  # Celo Sepolia
}


def _unknown(code: ErrorCode, stage: Stage, message: str, tx: str | None = None) -> Outcome:
    """A `settlement_unknown` outcome: sent, but the result isn't known yet."""
    return unknown(code, stage, message, tx)


class Tokens:
    """Reads a challenge's amount. Mixed into `attach()`'s hooks and the session transport.

    Subclasses set `self.assets` to `{lowercase address: (symbol, decimals)}`."""

    assets: dict[str, tuple[str, int | None]]

    def token_of(self, challenge: ChallengeLike) -> tuple[str, int | None]:
        """Return the currency symbol and decimals of the challenge's amount, or None for unknown decimals.

        The decimals come from what Provo knows (`assets=`, the built-in tables, ISO 4217 for Stripe), never from
        the challenge. pympp signs the atomic amount whatever decimals the seller states, so trusting the stated
        value would let the seller choose the scale Provo records. A challenge that states different decimals
        from the token's is unreadable too."""
        symbol, decimals = self._known(challenge)
        stated = ((challenge.request or {}).get("methodDetails") or {}).get("decimals")
        if decimals is not None and isinstance(stated, int) and not isinstance(stated, bool) and stated != decimals:
            return symbol, None
        return symbol, decimals

    def _known(self, challenge: ChallengeLike) -> tuple[str, int | None]:
        r = challenge.request or {}
        currency = str(r.get("currency") or r.get("asset") or "")
        if currency.lower() in self.assets:
            return self.assets[currency.lower()]
        if currency.lower() in TEMPO_TOKENS:
            return TEMPO_TOKENS[currency.lower()]
        if challenge.method == "stripe" and iso_decimals(currency) is not None:
            return currency.upper(), iso_decimals(currency)
        if currency.lower() in EVM_TOKENS:
            return EVM_TOKENS[currency.lower()]
        return currency, None

    def _price(self, challenge: ChallengeLike) -> dict | None:
        """The challenge's amount, as a Money dict, or None when a receipt can't hold it."""
        symbol, decimals = self.token_of(challenge)
        try:
            return holdable(money((challenge.request or {}).get("amount") or 0, decimals, symbol))
        except (TypeError, ValueError):  # not a whole number of the token's units
            return None

    def _payable(self, challenge: ChallengeLike) -> bool:
        """Whether its amount can be read, so that what is paid can be recorded."""
        return self.token_of(challenge)[1] is not None and self._price(challenge) is not None

    def _unreadable(self, challenge: ChallengeLike) -> str:
        """Why a challenge's amount can't be read, for its receipt."""
        if self.token_of(challenge)[1] is not None:
            return UNREADABLE_PRICE
        symbol, decimals = self._known(challenge)
        if decimals is None:
            return "unknown token decimals (declare it in assets=)"
        stated = ((challenge.request or {}).get("methodDetails") or {}).get("decimals")
        return f"the challenge states {stated} decimals for {symbol}, which has {decimals}"

    def offer_of(self, challenge: ChallengeLike) -> dict:
        r = challenge.request or {}
        symbol, decimals = self.token_of(challenge)
        details = r.get("methodDetails") or {}
        chain = details.get("chainId")
        if r.get("scheme") == "exact":  # x402 offer: CAIP-2 network
            network = r.get("network")
        elif challenge.method == "stripe":
            network = details.get("networkId")
        else:
            network = f"{challenge.method}:{chain}" if chain is not None else challenge.method
        return {
            "amount": self._price(challenge),
            "offerRef": challenge.id,
            "expires": challenge.expires,
            "network": network,
            "payTo": r.get("recipient") or r.get("payTo"),
            "decimals": decimals,
            "asset": r.get("currency"),  # the token's contract, for a vault to check what it signs; not in the receipt
        }
