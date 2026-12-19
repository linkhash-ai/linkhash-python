"""The outcome vocabulary's registry: every term it has, as one JSON object built from the library's own tables.

specs/pov-registry.json is this object written out, and a project test keeps the two equal. See section 12 of the
outcome vocabulary (specs/provo-outcome-vocabulary.md).
"""

from __future__ import annotations

from .error_codes import CODES, RETRYABLE_ACTIONS, RetryAction
from .outcome import TERMINAL, FinalityClass, PendingReason, Stage, Status

__all__ = [
    "VERSION",
    "registry",
]

VERSION = "1.0"  # the outcome vocabulary's version, as its title gives it


def registry() -> dict:
    """Return the vocabulary's terms, in the order the vocabulary lists them."""
    return {
        "vocabulary": "POV",
        "version": VERSION,
        "statuses": [{"status": s.value, "terminal": s in TERMINAL} for s in Status],
        "stages": [s.value for s in Stage],
        "finalityClasses": [f.value for f in FinalityClass],
        "pendingReasons": [p.value for p in PendingReason],
        "retryActions": [{"retryAction": a.value, "retryable": a in RETRYABLE_ACTIONS} for a in RetryAction],
        "errorCodes": [
            {
                "code": code.value,
                "stages": [s.value for s in Stage if s.value in row.stages],
                "retryAction": row.action.value,
                "retryable": row.retryable,
            }
            for code, row in CODES.items()
        ],
    }
