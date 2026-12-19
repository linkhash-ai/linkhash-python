"""What Provo reads from the x402 SDK: its client's refusal wording, its facilitators' error reasons, its schemas'
fields, its client's hooks, its token tables and its payment-identifier extension."""

from __future__ import annotations

from typing import TYPE_CHECKING

from . import _imports, _read, _refusals
from ._x402_reasons import REVIEWED
from ._x402_refusals import REVIEWED as REVIEWED_REFUSALS

if TYPE_CHECKING:
    from ._report import Checks

DIST = PACKAGE = "x402"
CLIENT = ("x402/client",)  # where its client words why it refuses before signing

# The fields Provo reads from the SDK's own schemas, and what a renamed one would do
FIELDS = {
    "x402.schemas.SettleResponse": {
        "success": "every settlement reads as refused",
        "transaction": "a settled payment names no transaction: settlement_unknown",
        "errorReason": "a refusal has no reason: counterparty_rejected",
        "amount": "an upto payment's amount isn't read: settlement_unknown until resolve()",
        "extra": "a payment channel's state isn't read from the seller's answer",
    },
    "x402.schemas.PaymentRequired": {
        "accepts": "Provo can't read the seller's offers",
        "error": "the seller's own words on a refusal aren't kept",
        "resource": "the receipt doesn't name the resource paid for",
    },
    "x402.schemas.PaymentRequirements": {
        name: "Provo can't read the seller's terms"
        for name in ("scheme", "network", "asset", "amount", "pay_to", "max_timeout_seconds", "extra")
    },
    "x402.schemas.v1.PaymentRequirementsV1": {"max_amount_required": "Provo can't read a v1 seller's price"},
    "x402.schemas.PaymentCreationFailureContext": {
        "error": "a receipt can't name what stopped a payment that was never created",
    },
}
HOOKS = (
    "set_spend_controls",
    "on_before_payment_creation",
    "on_after_payment_creation",
    "on_payment_creation_failure",
    "on_payment_response",
    "register_policy",
    "register_extension",
    "get_extensions",
)


def check(c: Checks) -> None:
    from linkhash.provo.sdk_tables import X402_MAY_HAVE_MOVED as MAY_HAVE_MOVED
    from linkhash.provo.sdk_tables import X402_MISREAD as MISREAD
    from linkhash.provo.sdk_tables import X402_SDK_REFUSALS as SDK_REFUSALS
    from linkhash.provo.sdk_tables import x402_sdk_refusal as sdk_refusal
    from linkhash.provo.sdk_tables import x402_settle_refusal as settle_refusal

    _imports.check(c, PACKAGE)
    for text, _, reason in SDK_REFUSALS:
        c.need(
            _read.says(PACKAGE, text, CLIENT),
            f'the refusal wording "{text}"',
            "x402's client",
            f"that refusal is recorded as failed, validation_failed, not as {reason}",
        )

    c.review(
        _refusals.refusals(PACKAGE, CLIENT, ("NoMatchingRequirementsError",)),
        REVIEWED_REFUSALS,
        'the refusal wording "{value}"',
        "x402's client",
        lambda wording: _refusals.read_as(*sdk_refusal(wording)),
    )

    reasons = _read.constants(PACKAGE, "ERR_")
    for reason in sorted({*MISREAD, *MAY_HAVE_MOVED, "settlement_pending"}):
        c.need(
            reason in reasons,
            f'the errorReason "{reason}"',
            "x402's ERR_ constants",
            "Provo's rule for it no longer applies: check what replaced it",
        )

    def read_as(reason: str) -> str:
        code, stage = settle_refusal(reason)
        return (
            f"failed, {code.value} at {stage.value} (settlement_unknown if its reply names a transaction): "
            "check it can't mean the money moved"
        )

    c.review(reasons, REVIEWED, 'the errorReason "{value}"', "x402's ERR_ constants", read_as)

    for path, fields in FIELDS.items():
        model = _read.find(path)
        c.need(model is not None, path, "x402's schemas", "Provo can't read x402's messages")
        for name, then in fields.items() if model is not None else ():
            c.need(_read.has_field(model, name), f"{path.rsplit('.', 1)[1]}.{name}", path, then)

    for path in ("x402.x402ClientSync", "x402.x402Client"):
        client = _read.find(path)
        for hook in HOOKS:
            c.need(
                hasattr(client, hook), f"{path.rsplit('.', 1)[1]}.{hook}", path, "attach() can't hook into the client"
            )

    for network in ("evm", "svm", "tvm"):  # its token tables: a token in none is refused before signing
        module = f"x402.mechanisms.{network}.default_assets"
        if need := _read.missing_dependency(module):
            c.skip(f"{network}'s token table ({module}) needs {need}, which isn't installed")
            continue
        c.need(
            _read.find(f"{module}.find_default_asset") is not None,
            f"{module}.find_default_asset",
            "x402's token tables",
            f"Provo can't tell its {network} tokens' decimals: payments in them are refused before signing",
        )

    extension = "x402.extensions.payment_identifier"
    for name in ("is_valid_payment_id", "append_payment_identifier_to_extensions"):
        c.need(
            _read.find(f"{extension}.{name}") is not None,
            f"{extension}.{name}",
            "x402's payment-identifier extension",
            "the payment's idempotency key isn't sent to sellers that declare the extension",
        )
    c.need(
        _read.says(PACKAGE, "payment-identifier", ("x402/extensions/payment_identifier",)),
        'the extension\'s name "payment-identifier"',
        extension,
        "Provo can't tell which sellers declare it",
    )
