"""What Provo reads from AP2's SDK: the limits a user's mandate can carry and their fields, and what its check of a
UCP business's signature on a checkout (`jwt_helper.verify_jwt`) takes and raises."""

from __future__ import annotations

import typing
from typing import TYPE_CHECKING

from . import _imports, _read

if TYPE_CHECKING:
    from ._report import Checks

DIST = PACKAGE = "ap2"
MANDATE = "ap2.sdk.generated.open_payment_mandate"
FIELDS = {f"{MANDATE}.Budget": ("max", "currency"), f"{MANDATE}.AmountRange": ("max", "min", "currency")}
# AP2's SDK checks a UCP business's signature on a checkout with its JWS library (jwcrypto): its key type, which
# jwt_helper.verify_jwt takes, and its errors' base class, which says the signature doesn't hold
SIGNATURE = ("jwcrypto.jwk.JWK", "jwcrypto.common.JWException")


def limit_types() -> frozenset[str] | None:
    """The limits an open payment mandate can carry: the classes its constraints field takes."""
    model = _read.find(f"{MANDATE}.OpenPaymentMandate")
    field = (getattr(model, "model_fields", None) or {}).get("constraints")
    if field is None:
        return None
    found, todo = set(), [field.annotation]
    while todo:
        t = todo.pop()
        if isinstance(t, type) and t.__module__.startswith(PACKAGE):
            found.add(t.__name__)
        todo += list(typing.get_args(t))
    return frozenset(found) or None


def check(c: Checks) -> None:
    from linkhash.provo.sdk_tables import AP2_MONEY_LIMITS as MONEY_LIMITS
    from linkhash.provo.sdk_tables import AP2_SIGNED_LIMITS as SIGNED_LIMITS
    from linkhash.provo.sdk_tables import AP2_UNCHECKED_LIMITS as UNCHECKED_LIMITS

    _imports.check(c, PACKAGE)
    known = {*MONEY_LIMITS, *SIGNED_LIMITS, *UNCHECKED_LIMITS}
    limits = limit_types()
    if limits is None:
        c.need(False, "OpenPaymentMandate.constraints", MANDATE, "Provo can't read a mandate's limits")
    else:
        for name in sorted(known):
            c.need(
                name in limits,
                f"the mandate limit {name}",
                f"{MANDATE}.OpenPaymentMandate.constraints",
                "check_chain no longer finds it in a mandate: check what replaced it",
            )
        c.review(
            limits,
            known,
            "the mandate limit {value}",
            f"{MANDATE}.OpenPaymentMandate.constraints",
            "AP2's SDK checks it when a payment is decided, but check_chain doesn't check it from the receipts",
        )
    for path, fields in FIELDS.items():
        model = _read.find(path)
        for name in fields:
            c.need(
                model is not None and _read.has_field(model, name),
                f"{path.rsplit('.', 1)[1]}.{name}",
                path,
                "check_chain misreads the mandate's budget",
            )
    for path in SIGNATURE:
        c.need(
            _read.find(path) is not None,
            path,
            "AP2's SDK's JWS library (jwcrypto)",
            "Provo can't check a UCP business's signature on its checkouts",
        )
