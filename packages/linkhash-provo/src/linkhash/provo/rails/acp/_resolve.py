"""Ask the merchant again about an open ACP checkout (`pending` or `settlement_unknown`), and resolve it once the
answer is final. Never pays again.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..._internal._checkout import _json, unreachable
from ..._internal.block._receipts import check_own_receipt, resolving_receipt
from ...spec.receipt import Receipt, allowed_detail, as_dict
from ._common import RAIL, RAIL_DETAIL_KEYS, log, version_header
from ._outcome import session_outcome

if TYPE_CHECKING:
    import httpx
    from linkhash.core.signing import RecordSigner


def resolve(
    receipt: Receipt | dict, *, prev_hash: str | None, signer: RecordSigner, http: httpx.Client
) -> Receipt | None:
    """Ask the merchant again about an open checkout, by fetching its session.

    Never pays again.

    Args:
        receipt: The open receipt.
        prev_hash: The hash of your newest receipt; the new receipt is linked after it.
        signer: The key that signed the open receipt; it signs the new one.
        http: An `httpx.Client` with your merchant auth.

    Returns:
        A new receipt that resolves the open one if the session is now completed, canceled or expired, else None. None
        too when the merchant can't be reached.

    Raises:
        ValueError: The receipt was edited, wasn't signed by `signer`, or records no checkout session.
    """
    d = _open(receipt, signer)
    if d is None:
        return None
    try:
        response = http.get(d["railDetail"]["sessionUrl"], headers=version_header(http))
    except unreachable() as e:
        log.warning("acp: couldn't reach the merchant to resolve %s: %s", d.get("receiptId"), e)
        return None
    return _resolved(d, response, prev_hash, signer)


async def aresolve(
    receipt: Receipt | dict, *, prev_hash: str | None, signer: RecordSigner, http: httpx.AsyncClient
) -> Receipt | None:
    """Ask the merchant again about an open checkout, through an async client.

    Args:
        receipt: The open receipt.
        prev_hash: The hash of your newest receipt; the new receipt is linked after it.
        signer: The key that signed the open receipt; it signs the new one.
        http: An `httpx.AsyncClient` with your merchant auth.

    Returns:
        The resolving receipt, or None, as `resolve()` returns it.

    Raises:
        ValueError: The receipt was edited, wasn't signed by `signer`, or records no checkout session.
    """
    d = _open(receipt, signer)
    if d is None:
        return None
    try:
        response = await http.get(d["railDetail"]["sessionUrl"], headers=version_header(http))
    except unreachable() as e:
        log.warning("acp: couldn't reach the merchant to resolve %s: %s", d.get("receiptId"), e)
        return None
    return _resolved(d, response, prev_hash, signer)


def _open(receipt: Receipt | dict, signer: RecordSigner) -> dict | None:
    d = as_dict(receipt)
    check_own_receipt(d, signer)
    if d["outcome"]["status"] not in ("pending", "settlement_unknown"):
        return None
    if not (d.get("railDetail") or {}).get("sessionUrl"):
        raise ValueError("this receipt records no checkout session to ask about")
    return d


def _resolved(d: dict, response: httpx.Response, prev_hash: str | None, signer: RecordSigner) -> Receipt | None:
    body = _json(response)
    if not response.is_success or not isinstance(body, dict):
        log.warning("acp: the merchant answered %s for %s", response.status_code, d.get("receiptId"))
        return None
    detail: dict = {}
    outcome = session_outcome(body, d.get("offer"), detail)
    if not outcome.is_terminal:
        return None
    if body.get("status") not in ("completed", "canceled", "expired"):
        return None  # still open: a message alone isn't the merchant's final word
    kept, _ = allowed_detail(detail, RAIL_DETAIL_KEYS)
    kept.pop("rail", None)
    return resolving_receipt(
        d, outcome, rail=RAIL, via="merchant_query", prev_hash=prev_hash, signer=signer, detail=kept
    )
