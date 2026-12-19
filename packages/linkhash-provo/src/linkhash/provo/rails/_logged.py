"""Writing a receipt's debug detail to the log.

A rail keeps some of what the other party said out of the receipt it signs, such as a seller's own message, and
names those fields in the receipt as "logged" (section 3.1 of specs/provo-receipt-format.md). This writes them to
the log, by the receipt's id and hash, so whoever looks into a payment can find them.
"""

from __future__ import annotations

import json
import logging

from ..spec.receipt import Receipt

log = logging.getLogger("linkhash.provo")


def logged(receipt: Receipt, debug: dict) -> Receipt:
    """Write a receipt's debug fields to the log at DEBUG level, and return the receipt."""
    if debug and log.isEnabledFor(logging.DEBUG):
        log.debug(
            "rail detail for receipt %s (%s): %s",
            receipt.receipt_id,
            receipt.receipt_hash,
            json.dumps(debug, default=str, sort_keys=True)[:4096],
            extra={"receipt_id": receipt.receipt_id},
        )
    return receipt
