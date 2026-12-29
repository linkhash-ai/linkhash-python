"""`RailChecks`: the base of each rail's own receipt checks for `verify()`."""

from __future__ import annotations

from typing import TYPE_CHECKING

from linkhash.core.parse import dict_at

from ...spec.resolution import ResolutionCheck

if TYPE_CHECKING:
    from collections.abc import Iterable


class RailChecks:
    """The base of a rail's own checks, passed to `verify(..., checks=[...])`.

    The checks read the rail's `railDetail`, which the core `verify()` never reads. The base checks the resolution
    rule: a receipt that names `railDetail.resolvesReceiptId` must resolve an open receipt earlier in its chain
    (section 3.3 of the receipt format spec, specs/provo-receipt-format.md). A rail adds its own checks by
    overriding `check_receipt()`, and checks across chains by overriding `check_chains()`.

    Attributes:
        rail: The rail whose receipts these checks read, such as "x402".
    """

    rail = ""

    def check_chain(self, chain: list[dict]) -> tuple[str, str | None] | None:
        """Check this rail's receipts in one chain.

        Args:
            chain: One chain's receipts, as dicts, in chain order.

        Returns:
            (what's wrong, the id of the receipt it shows in), or None when every receipt passes.
        """
        from linkhash.core.chain import GENESIS

        windowed = bool(chain) and chain[0].get("prevReceiptHash") != GENESIS  # continues a chain verified before
        resolutions = ResolutionCheck(windowed)
        for r in chain:
            detail = dict_at(r, "railDetail")
            if detail.get("rail") != self.rail:
                resolutions.check(r, None)
                continue
            error = resolutions.check(r, detail.get("resolvesReceiptId")) or self.check_receipt(r, detail)
            if error:
                return f"{self.rail}: {error}", r.get("receiptId")
        return None

    def check_receipt(self, r: dict, detail: dict) -> str | None:
        """Check one of this rail's receipts, for example that its rail detail agrees with its offer.

        The base checks nothing more. A rail overrides it.

        Args:
            r: The receipt, as a dict.
            detail: The receipt's `railDetail`.

        Returns:
            What's wrong with the receipt, or None.
        """
        return None

    def check_chains(self, chains: list[list[dict]]) -> tuple[str, str | None] | None:
        """Check what only every chain together shows. `verify()` runs it after each chain's own checks.

        The base checks nothing. A rail overrides it.

        Args:
            chains: Every chain given to `verify()`, each a list of receipts in chain order.

        Returns:
            (what's wrong, the id of the receipt it shows in), or None.
        """
        return None

    @staticmethod
    def same(r: dict, detail: dict, pairs: Iterable[tuple[str, str]]) -> str | None:
        """Check that each rail detail field equals the offer's matching field, where both are present.

        Args:
            r: The receipt, as a dict.
            detail: The receipt's `railDetail`.
            pairs: (rail detail key, offer key) pairs to compare.

        Returns:
            What differs, or None.
        """
        offer = dict_at(r, "offer")
        for dk, ok in pairs:
            if detail.get(dk) is not None and offer.get(ok) is not None and detail[dk] != offer[ok]:
                return f"railDetail.{dk} differs from the offer's {ok}"
        return None
