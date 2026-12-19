"""Check a receipt's times: each an RFC 3339 date-time with its offset, or null.

A payment handed to its rail (stage submit or settle) must say when, in `railSubmittedAt`: a decision token's expiry
is checked against it, so a receipt that left it out would skip that check.
"""

from __future__ import annotations

from linkhash.core.parse import dict_at
from linkhash.core.times import parse_rfc3339

TIMES = ("createdAt", "policyAt", "railSubmittedAt", "finalAt")
SUBMITTED_STAGES = ("submit", "settle")  # from these stages on, the payment was handed to the rail


def handed_to_the_rail(receipt: dict) -> bool:
    """Whether the receipt's outcome says the payment was handed to its rail (stage submit or settle)."""
    return dict_at(receipt, "outcome").get("stage") in SUBMITTED_STAGES


def problem(receipt: dict) -> str | None:
    """Return what is wrong with the receipt's times, or None."""
    times = dict_at(receipt, "timestamps")
    for name in TIMES:
        said = times.get(name)
        if said is None:
            continue
        try:
            parse_rfc3339(said)
        except ValueError:
            return f"malformed receipt: timestamps.{name} is an RFC 3339 time with its offset, or null"
    if times.get("railSubmittedAt") is None and handed_to_the_rail(receipt):
        stage = dict_at(receipt, "outcome").get("stage")
        return f"malformed receipt: a payment handed to its rail (stage {stage}) says when (timestamps.railSubmittedAt)"
    return None
