"""The refusal messages x402 2.28.0's client writes, with {} for what each fills in, each reviewed against Provo's
wording for it.

A newer x402 that writes one not listed here is reported for review. Provo reads such a refusal as its default
(failed, validation_failed) unless one of its own wordings matches.
"""

REVIEWED = frozenset(
    {
        "All payment requirements were rejected by spend_controls.allowed_assets max_amount_per_payment. Raise the per-asset cap, or omit max_amount_per_payment to allow uncapped (default assets then fall back to the top-level USD cap).",
        "All payment requirements were rejected by spend_controls.max_amount_per_payment ({}{}). Raise max_amount_per_payment, set it to False to disable, set allowed_assets[].max_amount_per_payment for a per-asset atomic cap, or set spend_controls: False to disable all spend controls.",
        "All payment requirements were rejected by spend_controls: only default assets or entries in spend_controls.allowed_assets are allowed. Add an allowed_assets entry for non-default tokens, set allowed_assets: True, or set spend_controls: False.",
        "All requirements filtered out by policies",
        "No payment requirements match registered schemes",
        "No payment requirements with a recognized paymentFlow for x402 version: 2",
    }
)
