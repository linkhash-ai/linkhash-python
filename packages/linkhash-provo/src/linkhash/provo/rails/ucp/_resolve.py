"""`resolve()`, `aresolve()` and `aresolve_mcp()`: ask the business again about an open checkout. Never pays again.

An open checkout is one whose receipt is pending or settlement_unknown."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..._adapters._checkout import _json, unreachable
from ..._adapters._reply import mcp_object
from ..._adapters.block._receipts import check_own_receipt, resolving_receipt
from ...spec.outcome import FinalityClass
from ...spec.receipt import Receipt, allowed_detail, as_dict
from ._common import RAIL, RAIL_DETAIL_KEYS, _is_checkout, log
from ._outcome import checkout_outcome

if TYPE_CHECKING:
    import httpx
    from linkhash.core.signing import RecordSigner

    from ..._adapters.picking._marks import McpSession


def resolve(
    receipt: Receipt | dict,
    *,
    prev_hash: str | None,
    signer: RecordSigner,
    http: httpx.Client,
    finality: dict | None = None,
) -> Receipt | None:
    """Ask the business again about a pending or `settlement_unknown` checkout, with Get Checkout. Never pays again.

    Only a terminal status (completed or canceled) is the business's final word. Anything else, an error status, or
    a business that can't be reached leaves the receipt open.

    Args:
        receipt: The open receipt, as a `Receipt` or a dict. It must be unedited and signed by `signer`.
        prev_hash: The hash of your newest receipt, which the new receipt links after.
        signer: The agent's receipt key.
        http: An `httpx.Client` with your UCP-Agent header and auth.
        finality: How final a completed checkout is, by handler id, as for `attach()`.

    Returns:
        A new receipt that resolves the open one, or None when the receipt isn't open or the checkout isn't final.

    Raises:
        ValueError: The receipt was edited, isn't signed by `signer`, or records no checkout URL.
    """
    d = _open(receipt, signer, "sessionUrl")
    if d is None:
        return None
    try:
        response = http.get(d["railDetail"]["sessionUrl"])
    except unreachable() as e:
        log.warning("ucp: couldn't reach the business to resolve %s: %s", d.get("receiptId"), e)
        return None
    return _resolved(d, response.status_code, _json(response), prev_hash, signer, finality)


async def aresolve(
    receipt: Receipt | dict,
    *,
    prev_hash: str | None,
    signer: RecordSigner,
    http: httpx.AsyncClient,
    finality: dict | None = None,
) -> Receipt | None:
    """Do what `resolve()` does, through an `httpx.AsyncClient`.

    Args:
        receipt: The open receipt, as a `Receipt` or a dict.
        prev_hash: The hash of your newest receipt, which the new receipt links after.
        signer: The agent's receipt key.
        http: An `httpx.AsyncClient` with your UCP-Agent header and auth.
        finality: As for `resolve()`.

    Returns:
        A new receipt that resolves the open one, or None.

    Raises:
        ValueError: The receipt was edited, isn't signed by `signer`, or records no checkout URL.
    """
    d = _open(receipt, signer, "sessionUrl")
    if d is None:
        return None
    try:
        response = await http.get(d["railDetail"]["sessionUrl"])
    except unreachable() as e:
        log.warning("ucp: couldn't reach the business to resolve %s: %s", d.get("receiptId"), e)
        return None
    return _resolved(d, response.status_code, _json(response), prev_hash, signer, finality)


async def aresolve_mcp(
    receipt: Receipt | dict,
    *,
    prev_hash: str | None,
    signer: RecordSigner,
    session: McpSession,
    ucp_agent: dict,
    finality: dict | None = None,
) -> Receipt | None:
    """Do what `resolve()` does over UCP's MCP binding, calling `get_checkout`.

    Args:
        receipt: The open receipt, as a `Receipt` or a dict.
        prev_hash: The hash of your newest receipt, which the new receipt links after.
        signer: The agent's receipt key.
        session: An MCP client session, attached or not.
        ucp_agent: Your UCP-Agent metadata, for example `{"profile": url}`.
        finality: As for `resolve()`.

    Returns:
        A new receipt that resolves the open one, or None.

    Raises:
        ValueError: The receipt was edited, isn't signed by `signer`, or records no checkout id.
    """
    d = _open(receipt, signer, "sessionId")
    if d is None:
        return None
    try:
        result = await session.call_tool(
            "get_checkout", {"meta": {"ucp-agent": ucp_agent}, "id": d["railDetail"]["sessionId"]}
        )
    except Exception as e:
        log.warning("ucp: couldn't reach the business to resolve %s: %s", d.get("receiptId"), e)
        return None
    if getattr(result, "is_error", None) or getattr(result, "isError", None):
        return None
    return _resolved(d, 200, mcp_object(result), prev_hash, signer, finality)


def _open(receipt: Receipt | dict, signer: RecordSigner, needs: str) -> dict | None:
    d = as_dict(receipt)
    check_own_receipt(d, signer)
    if d["outcome"]["status"] not in ("pending", "settlement_unknown"):
        return None
    if not (d.get("railDetail") or {}).get(needs):
        raise ValueError("this receipt records no checkout to ask about")
    return d


def _resolved(
    d: dict, status: int, body: object, prev_hash: str | None, signer: RecordSigner, finality: dict | None
) -> Receipt | None:
    if not 200 <= status < 300 or not _is_checkout(body):
        log.warning("ucp: the business answered %s for %s", status, d.get("receiptId"))
        return None
    if body.get("status") not in ("completed", "canceled"):
        return None  # still open: only a terminal status is the business's final word
    detail: dict = {}
    handler = (d.get("railDetail") or {}).get("handlerId")
    final = FinalityClass((finality or {}).get(handler, FinalityClass.REVERSIBLE_WINDOW))
    outcome = checkout_outcome(body, d.get("offer"), detail, final)
    if not outcome.is_terminal:
        return None
    kept, _ = allowed_detail(detail, RAIL_DETAIL_KEYS)
    kept.pop("rail", None)
    return resolving_receipt(
        d, outcome, rail=RAIL, via="merchant_query", prev_hash=prev_hash, signer=signer, detail=kept
    )
