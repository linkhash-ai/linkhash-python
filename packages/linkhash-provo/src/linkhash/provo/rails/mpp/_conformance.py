"""`pov_outcome()`: MPP's events mapped to outcomes, for the outcome vocabulary's conformance vectors.

Each event is mapped by the same function the receipts use. `provo pov-conformance` runs it against
specs/pov-vectors/mpp.json."""

from __future__ import annotations

from linkhash.core.times import parse_rfc3339

from ..._adapters._conformance import as_carried
from ...spec.outcome import Outcome
from ._outcome import answered, paid


def pov_outcome(event: dict) -> Outcome:
    """Map one MPP event to the outcome its receipt would carry.

    This is the mapping the outcome vocabulary (specs/provo-outcome-vocabulary.md, section 10.2) defines for MPP.

    Args:
        event: The event, named by `event["event"]`. `"answered"` is a paid request that came back unpaid, with
            `status`, `problem` (an RFC 9457 `type` and `detail`), `freshChallenge` (`id` and `expires`, for a 402)
            and `url`. `"paid"` is a 200 with a Payment-Receipt, with `reference`, `method` and `amount`.

    Returns:
        The outcome, as a receipt carries it.

    Raises:
        ValueError: The event names a kind this rail doesn't read.
    """
    kind = event.get("event")
    if kind == "answered":
        fresh = event.get("freshChallenge")
        if fresh is not None:
            fresh = {**fresh, "expires": parse_rfc3339(fresh["expires"]) if fresh.get("expires") else None}
        return as_carried(answered(event.get("status"), event.get("problem") or {}, fresh, event.get("url")))
    if kind == "paid":
        return as_carried(paid(event["reference"], event.get("method"), event["amount"]))
    raise ValueError(f"an MPP event this adapter doesn't read: {kind!r}")
