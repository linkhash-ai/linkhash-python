"""x402's own receipt checks: `verify(..., checks=[X402Checks()])`."""

from __future__ import annotations

from ..._internal._install import pip
from ..._internal.block._checks import RailChecks
from ...spec.channels import check_chains
from . import _batch


class X402Checks(RailChecks):
    """x402's own checks, for `verify(..., checks=[X402Checks()])`.

    They read x402's `railDetail`, which the core `verify()` never does. Beyond the resolution rule every rail checks,
    `railDetail` must agree with the offer (the same network and `payTo`), and a batch-settlement request's voucher
    must be signed by its channel's payer authorizer for its running total.

    Across every chain at once, for each batch-settlement channel: what was claimed and came back is at most what was
    escrowed, the claims' running totals only rise, each request's is above the last one shown accepted, and each
    deposit and on-chain movement is recorded once. Many instances of an agent can share one key, each with its own
    chain, so this spans chains.
    """

    rail = "x402"

    def check_receipt(self, r: dict, detail: dict) -> str | None:
        """Check one x402 receipt's rail details against its offer, and its voucher if it has one.

        Args:
            r: The receipt.
            detail: Its `railDetail`.

        Returns:
            What's wrong, or None.

        Raises:
            ImportError: A voucher needs eth-abi, eth-hash and eth-account, which aren't installed.
        """
        found = self.same(r, detail, [("network", "network"), ("payTo", "payTo")])
        voucher = detail.get("scheme") == _batch.SCHEME and detail.get("voucherSignature")
        if found or not voucher or "resolvesVia" in detail:
            return found
        try:
            signer = _batch.voucher_signer(
                detail["voucherSignature"],
                channel=detail["channelId"],
                cumulative=int(detail["cumulativeAmount"]),
                chain_id=int(detail["chainId"]),
                escrow=detail["escrow"],
            )
        except (KeyError, TypeError, ValueError):
            return "its voucher can't be read"
        except ImportError as e:
            raise ImportError(
                "X402Checks reads a batch-settlement voucher with eth-abi, eth-hash and eth-account: "
                + pip("x402", "evm")
            ) from e
        if signer is None or signer.lower() != str(detail.get("payerAuthorizer") or "").lower():
            return "its voucher isn't signed by its channel's payer authorizer for its running total"
        return None

    def check_chains(self, chains: list[list[dict]]) -> tuple[str, str | None] | None:
        """Check every batch-settlement channel across all chains together.

        Args:
            chains: Every chain, each a list of receipts in chain order.

        Returns:
            `(what's wrong, the receipt id it shows in)`, or None.
        """
        return check_chains(chains, label="x402", mine=_channel)


def _channel(d: dict) -> bool:
    return d.get("rail") == "x402" and d.get("scheme") == _batch.SCHEME and bool(d.get("channelId"))
