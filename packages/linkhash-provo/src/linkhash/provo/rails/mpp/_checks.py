"""`MPPChecks`: MPP's own receipt checks for `provo.verify()`."""

from __future__ import annotations

from linkhash.core.parse import dict_at

from ..._internal._install import pip
from ..._internal.block._checks import RailChecks
from ...spec._holds import moved_though_failed
from ...spec.channels import check_chains
from . import _escrow
from ._common import RAIL


class MPPChecks(RailChecks):
    """MPP's own receipt checks, for `provo.verify(..., checks=[MPPChecks()])`.

    For each receipt: the resolution rule holds; `railDetail` names the same recipient and challenge as the offer;
    a failed payment whose pushed transfer moved is recorded as `failed` with `credential_invalid`, so its hold
    stays spent; and a session request's voucher is signed by its channel's signer for its running total.

    Across every chain at once, since many instances of an agent can share one key: for each payment channel, no more
    is settled or returned than was escrowed, settlements' running totals only rise, each request's is above the last
    one shown accepted, and each deposit and each on-chain movement is recorded once.
    """

    rail = RAIL

    def check_receipt(self, r: dict, detail: dict) -> str | None:
        """Check one MPP receipt's own fields.

        Args:
            r: The receipt, as a dict.
            detail: Its `railDetail`.

        Returns:
            What is wrong, or None when the receipt passes.

        Raises:
            ImportError: A session voucher needs checking and pympp's tempo extra is not installed.
        """
        found = self.same(r, detail, [("recipient", "payTo"), ("challengeId", "offerRef")])
        if found:
            return found
        outcome = dict_at(r, "outcome")
        pushed = detail.get("mode") == "push" and detail.get("txHash")
        if pushed and outcome.get("status") == "failed" and not moved_though_failed(r):
            code = dict_at(outcome, "error").get("code")
            return f"its pushed transfer moved (railDetail.txHash), but it's failed as {code}: no limit counts it"
        if detail.get("intent") != "session" or not detail.get("voucherSignature"):
            return None
        try:
            signer = _escrow.voucher_signer(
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
                "MPPChecks reads a session's vouchers with eth-abi, eth-hash and eth-account: " + pip("pympp", "tempo")
            ) from e
        if signer is None or signer.lower() != str(detail.get("authorizedSigner") or "").lower():
            return "its voucher isn't signed by its channel's signer for its running total"
        return None

    def check_chains(self, chains: list[list[dict]]) -> tuple[str, str | None] | None:
        """Check MPP's payment channels across every chain at once.

        Args:
            chains: Every chain's receipts, each chain in order.

        Returns:
            What is wrong and the id of the receipt that shows it, or None when the channels add up.
        """
        return check_chains(chains, label="mpp", mine=_session)


def _session(d: dict) -> bool:
    return d.get("rail") == RAIL and d.get("intent") == "session" and bool(d.get("channelId"))
