"""What Provo reads from UCP's SDK (ucp-sdk: UCP's schemas as models), through which it reads a business's
checkouts, orders and profile: the names it imports, the fields it reads on each model, the checkout and adjustment
statuses its models declare, and the error codes. And live: the version a business's profile says it speaks, against
the one Provo reads (a business's profile is public: no key is used)."""

from __future__ import annotations

import typing
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from . import _imports, _read
from ._report import Finding, LiveReport

if TYPE_CHECKING:
    import httpx

    from ._report import Checks

DIST, PACKAGE = "ucp-sdk", "ucp_sdk"
VERSION = "2026-08-25"  # the UCP version ucp-sdk's models, which Provo reads, are for
S = "ucp_sdk.models.schemas"
CHECKOUT = f"{S}.shopping.checkout.Checkout"
THREE_DS = "dev.ucp.common.payment.three_ds_challenge"  # the payer's 3DS step, an Action Provo reads
# Each model Provo reads a business's answer through, and the fields it reads on it (by name, or by alias)
FIELDS = {
    CHECKOUT: (
        "ucp",
        "id",
        "status",
        "currency",
        "totals",
        "messages",
        "order",
        "actions",
        "continue_url",
        "expires_at",
        "payment",
    ),
    f"{S}.shopping.types.order_confirmation.OrderConfirmation": ("id", "permalink_url"),
    f"{S}.common.types.total.Total": ("type", "amount"),
    f"{S}.common.types.message_error.MessageError": ("type", "code", "severity", "content"),
    f"{S}.common.types.error_response.ErrorResponse": ("ucp", "messages"),
    f"{S}.common.types.actions.Instance": ("id", "config"),
    f"{S}.common.payment_authentication.Actions": (THREE_DS,),
    f"{S}.shopping.order.Order": ("id", "currency", "adjustments"),
    f"{S}.shopping.types.adjustment.Adjustment": ("id", "type", "status", "totals"),
    f"{S}.profile.BusinessSchema": ("ucp",),
    f"{S}.ucp.BusinessSchema": ("services", "capabilities", "payment_handlers"),
    f"{S}.ucp.ResponseCheckoutSchema": ("payment_handlers",),
    f"{S}.service.BusinessSchema": ("transport", "endpoint"),
    f"{S}.payment_handler.ResponseSchema": ("id", "config"),
    f"{S}.common.payment_ap2_mandate.Ap2WithMerchantAuthorization": ("merchant_authorization",),
}
# The checkout statuses Provo's outcome reads, beyond those in which complete placed no order (ucp.NOT_PLACED)
OUTCOME_STATUSES = frozenset({"completed", "complete_in_progress", "requires_escalation", "canceled"})
ADJUSTMENTS = frozenset({"pending", "completed", "failed"})  # an order adjustment's: completed is money back
# UCP's standard error codes left to Provo's default (failed, validation_failed) on purpose: the business can't find
# the checkout, or needs the buyer's identity or a wider scope first (UCP's identity linking): nothing was charged
LEFT_TO_DEFAULT = frozenset({"not_found", "identity_required", "insufficient_scope"})
# The AP2 extension's error codes Provo's refusals name
AP2_CODES = frozenset({"mandate_required", "merchant_authorization_invalid", "merchant_authorization_missing"})


def _alias_values(path: str, *, examples: bool = False) -> frozenset[str]:
    """The strings a type alias of UCP's SDK names: its Literal's values, or (examples) the examples its Field gives."""
    alias = _read.find(path)
    value = getattr(alias, "__value__", None)
    if value is None:
        return frozenset()
    if not examples:
        return frozenset(_read.literals_of(value))
    found = [m for a in typing.get_args(value) for m in (getattr(a, "examples", None) or [])]
    return frozenset(x for x in found if isinstance(x, str))


def check(c: Checks) -> None:
    from linkhash.provo.sdk_tables import UCP_MESSAGE_CODES as MESSAGE_CODES
    from linkhash.provo.sdk_tables import UCP_NOT_PLACED as NOT_PLACED

    _imports.check(c, PACKAGE)
    for path, fields in FIELDS.items():
        model = _read.find(path)
        c.need(model is not None, path, "UCP's SDK", "Provo can't read a business's answers as UCP's schema has them")
        for name in fields if model is not None else ():
            c.need(_read.has_field(model, name), f"{path.rsplit('.', 1)[1]}.{name}", path, "Provo misreads it")

    statuses = _read.declared(_read.find(CHECKOUT), "status")
    known = set(NOT_PLACED) | OUTCOME_STATUSES
    if statuses is None:
        c.skip("Checkout.status: this version declares no values for it")
    else:
        for status in sorted(known):
            c.need(
                status in statuses,
                f'the checkout status "{status}"',
                f"{CHECKOUT}.status",
                "Provo's reading of it no longer applies",
            )
        c.review(
            statuses,
            known,
            'the checkout status "{value}"',
            f"{CHECKOUT}.status",
            "after complete, read as open (settlement_unknown) until resolve() reads one Provo knows",
        )
    adjustment = f"{S}.shopping.types.adjustment.Adjustment"
    kinds = _read.declared(_read.find(adjustment), "status")
    if kinds is None:
        c.skip("Adjustment.status: this version declares no values for it")
    else:
        c.need(
            "completed" in kinds,
            'the adjustment status "completed"',
            f"{adjustment}.status",
            "Provo finds no money back",
        )
        c.review(
            kinds, ADJUSTMENTS, 'the adjustment status "{value}"', f"{adjustment}.status", "not read as money back"
        )

    codes = f"{S}.common.types.error_code.ErrorCode"
    c.review(
        _alias_values(codes, examples=True),
        set(MESSAGE_CODES) | LEFT_TO_DEFAULT,
        'the error code "{value}"',
        codes,
        "recorded as failed, validation_failed (Provo's default)",
    )
    ap2 = f"{S}.common.payment_ap2_mandate.ErrorCode"
    declared = _alias_values(ap2)
    for code in sorted(AP2_CODES):
        c.need(code in declared, f'the AP2 error code "{code}"', ap2, "Provo's refusal names a code UCP no longer has")


def live(url: str, http: httpx.Client | None = None) -> LiveReport:
    """What the business at url says in its profile (/.well-known/ucp at its origin), read-only."""
    import httpx

    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return LiveReport(source="ucp", account=url, error="not an http(s) URL")
    profile = f"{parts.scheme}://{parts.netloc}/.well-known/ucp"
    client = http or httpx.Client(timeout=10)
    try:
        r = client.get(profile)
    except httpx.HTTPError as e:
        return LiveReport(source="ucp", account=url, error=f"couldn't reach it ({type(e).__name__})")
    finally:
        if http is None:
            client.close()
    if r.status_code != 200:
        return LiveReport(source="ucp", account=url, error=f"its profile ({profile}) answered {r.status_code}")
    try:
        body = r.json()
    except ValueError:
        return LiveReport(source="ucp", account=url, error="its profile isn't JSON")
    version = (body.get("ucp") or {}).get("version") if isinstance(body, dict) else None
    if not isinstance(version, str):
        return LiveReport(source="ucp", account=url, read=(("profile", 1),), error="its profile names no ucp.version")
    new = ()
    if version != VERSION:
        new = (
            Finding(
                what=f'the UCP version "{version}"',
                where=profile,
                then=f"Provo reads UCP {VERSION}: after complete, a checkout status that version doesn't define "
                "stays open (settlement_unknown) until resolve() reads one it does",
            ),
        )
    return LiveReport(source="ucp", account=url, read=(("profile", 1),), new=new, says=f"UCP {version}")
