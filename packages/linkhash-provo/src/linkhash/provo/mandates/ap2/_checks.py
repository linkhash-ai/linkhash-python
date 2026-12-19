"""`check_chain()` as one of `verify()`'s checks."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._check_chain import check_chain
from ._refs import PREFIX

if TYPE_CHECKING:
    from collections.abc import Iterable

    from jwcrypto.jwk import JWK, JWKSet


class MandateChecks:
    """`check_chain()` as one of `verify()`'s checks: `verify(receipts, keys, checks=[MandateChecks(...)])`.

    Reports the first receipt that went beyond its mandate, or whose mandate doesn't check out. A receipt with no
    mandate inside or given beside it isn't a finding.

    Args:
        issuer_keys: The issuers' public keys you trust: a JWK, a JWKSet, or a list of them.
        credits: Money that came back outside Provo, by receipt, as for `check_chain()`.
        mandates: The presentations kept beside the receipts, `{receiptId: presentation}`, for every chain given.

    Raises:
        TypeError: `mandates` isn't a dict.
    """

    def __init__(
        self,
        *,
        issuer_keys: JWK | JWKSet | Iterable[JWK | JWKSet],
        credits: dict | None = None,
        mandates: dict[str, str] | None = None,
    ) -> None:
        if mandates is not None and not isinstance(mandates, dict):
            raise TypeError("mandates: {receiptId: the AP2 presentation kept beside that receipt}")
        self.issuer_keys, self.credits, self.mandates = issuer_keys, credits, mandates or {}

    def check_chain(self, chain: list[dict]) -> tuple[str, str | None] | None:
        """Return (the first violation, its receiptId) in one chain, or None.

        Args:
            chain: One chain's receipts, in chain order.
        """
        mine = {r.get("receiptId"): r for r in chain}
        given = {rid: m for rid, m in self.mandates.items() if rid in mine}
        for rid in given:
            if not str((mine[rid].get("intent") or {}).get("mandateRef") or "").startswith(f"{PREFIX}:"):
                return "ap2: a mandate was given beside it, and it was made under none", rid
        reports = check_chain(chain, issuer_keys=self.issuer_keys, credits=self.credits, mandates=given)
        for report in reports:
            if report.violations:
                rid, why = report.violations[0]
                return why, rid
        return None
