"""How a receipt names the AP2 mandate it was made under: its `mandateRef`, `ap2:<mandate id>:<closed mandate hash>`."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...spec.receipt import as_dict

if TYPE_CHECKING:
    from collections.abc import Iterable

    from ...spec.receipt import Receipt


PREFIX = "ap2"


def ours(mandate_id: str, receipts: Iterable[Receipt | dict]) -> list[dict]:
    """Return the receipts made under this mandate, leaving out unresolved ones a later receipt resolved."""
    rs = [as_dict(r) for r in receipts]
    rs = [r for r in rs if str((r.get("intent") or {}).get("mandateRef") or "").startswith(f"{PREFIX}:{mandate_id}:")]
    resolved = {(r.get("railDetail") or {}).get("resolvesReceiptId") for r in rs} - {None}
    return [r for r in rs if r["receiptId"] not in resolved]
