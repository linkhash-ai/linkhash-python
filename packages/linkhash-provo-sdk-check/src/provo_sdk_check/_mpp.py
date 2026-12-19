"""What Provo reads from pympp (MPP's Python SDK, imported as mpp): its clients' refusal wording, its error
classes and what they carry, its problem types, and its challenges' fields."""

from __future__ import annotations

from typing import TYPE_CHECKING

from . import _imports, _read, _refusals
from ._mpp_refusals import REVIEWED as REVIEWED_REFUSALS

if TYPE_CHECKING:
    from ._report import Checks

DIST, PACKAGE = "pympp", "mpp"
CLIENT = ("client", "mpp/x402/_exact")  # where its clients word why they refuse before paying

# Provo tells these refusals apart by class name, and what a renamed one would do
CLASSES = {
    "NoMethodFoundError": "a challenge no method pays is recorded as failed, validation_failed",
    "InvalidChallengeError": "an expired challenge is recorded as failed, validation_failed",
    "PaymentExpiredError": "an expired challenge is recorded as failed, validation_failed",
    "InsufficientFundsError": "a payer short of funds is recorded as failed, validation_failed",
    "PaymentOutcomeUnknownError": "a payment whose result pympp couldn't confirm is recorded as refused, not open",
}
# ...and the attributes Provo reads from them
CARRIES = {
    "NoMethodFoundError": ("challenges", "methods"),
    "PaymentOutcomeUnknownError": ("cause", "transaction_hash"),
}
# Problem types left to the outcome vocabulary's default on purpose: the base type, and a 500's (Provo reads any 5xx
# as unknown)
LEFT_TO_DEFAULT = frozenset({"payment-error", "internal-payment-error"})
CHALLENGE = ("id", "method", "intent", "realm", "request")


def problem_types() -> frozenset[str]:
    """The problem types pympp's errors declare, as Provo's PROBLEMS names them: the path after /problems/."""
    found = set()
    for group in _read.classes(PACKAGE).values():
        for cls in group:
            t = getattr(cls, "type", None)
            if isinstance(t, str) and "/problems/" in t:
                found.add(t.split("/problems/", 1)[1].strip("/"))
    return frozenset(found)


def check(c: Checks) -> None:
    from linkhash.provo.sdk_tables import MPP_PROBLEMS as PROBLEMS
    from linkhash.provo.sdk_tables import MPP_REFUSALS as REFUSALS
    from linkhash.provo.sdk_tables import mpp_refusal as refusal

    _imports.check(c, PACKAGE)
    for text, _, reason in REFUSALS:
        c.need(
            _read.says(PACKAGE, text, CLIENT),
            f'the refusal wording "{text}"',
            "pympp's clients",
            f"that refusal is recorded as failed, validation_failed, not as your method's own limit ({reason})",
        )

    c.review(
        _refusals.refusals(PACKAGE, CLIENT),
        REVIEWED_REFUSALS,
        'the refusal wording "{value}"',
        "pympp's clients",
        lambda wording: _refusals.read_as(*refusal(ValueError(wording))),
    )

    classes = _read.classes(PACKAGE)
    for name, then in CLASSES.items():
        c.need(name in classes, f"the error class {name}", "pympp", then)
    for name, params in CARRIES.items():
        for cls in classes.get(name, ())[:1]:
            for param in params:
                c.need(_read.takes(cls, param), f"{name}.{param}", "pympp", "Provo can't read what the error says")

    types = problem_types()
    for key in sorted(PROBLEMS):
        c.need(
            key in types,
            f'the problem type "{key}"',
            "pympp's errors",
            "Provo's mapping for it no longer applies: check what replaced it",
        )
    c.review(
        types,
        set(PROBLEMS) | LEFT_TO_DEFAULT,
        'the problem type "{value}"',
        "pympp's errors",
        "a 402 with it is recorded as failed, counterparty_rejected (POV's default)",
    )

    challenge = _read.find("mpp.Challenge")
    c.need(challenge is not None, "mpp.Challenge", "pympp", "Provo can't read the seller's challenge")
    for name in CHALLENGE if challenge is not None else ():
        c.need(_read.has_field(challenge, name), f"Challenge.{name}", "mpp.Challenge", "Provo can't read the offer")
