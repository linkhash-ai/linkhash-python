"""A mandate's money: its currency, amounts in minor units as AP2 counts them, and the limits Provo refuses."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from typing import TYPE_CHECKING, cast

from ..._adapters.block._receipts import iso_decimals
from ...spec.models import EXACT

if TYPE_CHECKING:
    from ap2.sdk.generated.open_payment_mandate import Budget, ExecutionDate, OpenPaymentMandate


def execution_date(open_mandate: OpenPaymentMandate, when: datetime | None = None) -> str:
    """A date (today, unless given), in the form the mandate's ExecutionDate uses (AP2 compares the strings)."""
    found = next((c for c in open_mandate.constraints if type(c).__name__ == "ExecutionDate"), None)
    window = cast("ExecutionDate | None", found)  # the one told by its name
    now = when or datetime.now(UTC)
    bounds = [b for b in ((window.not_before, window.not_after) if window else ()) if b]
    if bounds and all("T" not in b for b in bounds):
        return now.strftime("%Y-%m-%d")
    return now.strftime("%Y-%m-%dT%H:%M:%SZ")


def own_currency(opened: OpenPaymentMandate) -> str | None:
    """An open mandate's own currency: the one its amount limits name (AmountRange, Budget), if any."""
    return next((cur for c in opened.constraints if (cur := getattr(c, "currency", None))), None)


def to_minor(amount: dict, currency: str | None) -> tuple[int | None, str | None]:
    """Return a money dict in its ISO 4217 currency's minor units (rounded up), or why it can't be counted.

    The currency must be the mandate's own when it has one; nothing is converted. `mandate()` and `check_chain()`
    both count with this, so they agree."""
    cur = str(amount["currency"]).upper()
    if currency and cur != currency:
        return None, f"ap2: {amount['currency']} isn't the mandate's currency ({currency}): nothing is converted"
    d = iso_decimals(cur)
    if d is None:
        return None, f"ap2: {amount['currency']} isn't an ISO 4217 currency, as AP2 counts"
    with localcontext(EXACT):  # whatever precision the host set
        return int(math.ceil(Decimal(amount["amount"]) * 10**d)), None


def money_of(minor: int, currency: str | None) -> dict:
    """Minor units as a Money dict in the mandate's currency (with no currency: the minor units as they are)."""
    d = iso_decimals(currency or "") or 0
    with localcontext(EXACT):
        return {"amount": format(Decimal(minor).scaleb(-d).normalize(), "f"), "currency": currency}


def budget_minor(budget: Budget) -> int:
    """Return the Budget's total in minor units, exactly as AP2's own check counts it (`int(max * 100)`).

    So what Provo says is left is what AP2 allows."""
    return int(budget.max * 100)


def check_fiat(open_mandate: OpenPaymentMandate) -> None:
    """Refuse a mandate whose amount limits aren't in an ISO 4217 currency.

    AP2 counts fiat. A token (USDC, ETH) is crypto, which your policy decides."""
    for c in open_mandate.constraints:
        cur = getattr(c, "currency", None)
        if cur is not None and iso_decimals(str(cur)) is None:
            raise ValueError(
                f"ap2: {cur} isn't an ISO 4217 currency: an AP2 mandate decides fiat only, and your policy decides "
                "crypto (provo.policy(), which counts both)"
            )


def check_budget_currency(open_mandate: OpenPaymentMandate, currency: str | None) -> None:
    """Refuse a Budget in a currency without 2 decimals.

    AP2's Budget check counts the budget in cents (`max * 100`) against amounts in the currency's own minor units,
    so it is only right for 2-decimal currencies."""
    if any(type(c).__name__ == "Budget" for c in open_mandate.constraints):
        d = iso_decimals(currency or "")
        if d is not None and d != 2:
            raise ValueError(
                f"ap2: AP2's Budget check counts in cents (max * 100), so a {currency} budget ({d} decimals) "
                "can't be checked right: use AmountRange alone, or a budget in a 2-decimal currency"
            )
