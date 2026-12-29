"""Afterward, with no secret: whether a chain of receipts stayed within the AP2 mandates they were made under."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from linkhash.core.times import parse_rfc3339

from .. import _beside
from ._money import budget_minor, execution_date, money_of, own_currency, to_minor
from ._refs import PREFIX, ours
from ._sdk import hops, key_id, require_sdk, verified

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from datetime import datetime

    from ap2.sdk.generated.open_payment_mandate import Budget
    from jwcrypto.jwk import JWK, JWKSet

    from ...spec.receipt import Receipt


MONEY_LIMITS = ("AmountRange", "Budget", "AgentRecurrence", "ExecutionDate")  # checked from what receipts charged


# checked from what the agent signed (each receipt's own closed mandate)
SIGNED_LIMITS = (
    "AllowedPayees",
    "AllowedPaymentInstruments",
    "AllowedPisps",
)
# Checked when a payment is decided, never from the receipts: it names the open checkout mandate, which none carries.
UNCHECKED_LIMITS = ("PaymentReference",)


COUNTED = ("settled", "settlement_unknown", "pending")  # what moved money, or may have


@dataclass
class MandateReport:
    """One mandate the receipts claim, and what `check_chain()` found.

    Attributes:
        mandate: The mandate's id, the hash in `mandateRef`.
        issuer: The id (`kid`) of the trusted key that signed it, or None if no trusted key did.
        ok: True when there is no violation.
        count: How many receipts were made under it.
        spent: What the receipts count as spent.
        left: What the Budget still allows, or None without a Budget.
        uses: How many payments counted.
        violations: (receiptId, reason) pairs, in the order the receipts were made.
        checked: Which of the mandate's limits were checked. `PaymentReference` never is: no receipt carries the open
            checkout mandate it names.
        flags: (receiptId, reason) pairs the receipts alone can't settle: spend over the Budget, which money that came
            back outside Provo may explain. Pass `credits=` to settle them.
        unchecked: The receipts whose own mandate checks weren't run, since they carry no presentation and none was
            given beside them. When no receipt has one, that is every receipt.
    """

    mandate: str
    issuer: str | None
    ok: bool
    count: int
    spent: dict | None
    left: dict | None
    uses: int
    violations: list[tuple[str, str]]
    checked: list[str]
    flags: list[tuple[str, str]] = field(default_factory=list)
    unchecked: list[str] = field(default_factory=list)


def check_chain(
    receipts: Iterable[Receipt | dict | str | bytes],
    *,
    issuer_keys: JWK | JWKSet | Iterable[JWK | JWKSet],
    credits: dict | None = None,
    mandates: Mapping[str, str] | None = None,
) -> list[MandateReport]:
    """Check, with no secret, whether the agent stayed within the users' AP2 mandates.

    Each receipt made under a mandate carries it in `intent.mandate`, or keeps it beside the receipt. Verify the
    receipts first with `provo.verify()`. For each mandate this checks that a trusted issuer signed it and that it
    hashes to the receipts' `mandateRef`; then, from what each receipt says was charged, the most per payment, the
    total, how many and when; then, from each receipt's closed mandate, whom it paid and with what.
    The checkout isn't compared. A payment in another currency than the mandate's is a violation.

    Args:
        receipts: The receipts, as `Receipt`s, dicts or JSON text.
        issuer_keys: The issuers' public keys you trust: a JWK, a JWKSet, or a list of them.
        credits: Money that came back outside Provo, by receipt, as `provo.check_refunds(...).credits()` gives it.
            Without it, spend over the Budget is a flag, not a violation, since the receipts can't tell overspending
            from money that came back.
        mandates: The presentations kept beside the receipts, `{receiptId: presentation}`
            (each `receipt.beside["mandate"]`). One given beside a receipt must be the one its `mandateRef` names.

    Returns:
        One `MandateReport` per mandate the receipts claim, in the order first claimed.

    Raises:
        ImportError: AP2's SDK isn't installed and a receipt carries a mandate to check.
        TypeError: `mandates` isn't `{receiptId: presentation}`.
        ValueError: `mandates` names a receipt that isn't given or wasn't made under an AP2 mandate.
    """
    rs = [_as_dict(r) for r in receipts]
    given = _beside.checked(mandates, rs)
    claimed: dict[str, None] = {}
    for r in sorted(rs, key=lambda x: (x.get("timestamps") or {}).get("createdAt") or ""):
        ref = str((r.get("intent") or {}).get("mandateRef") or "")
        if ref.startswith(f"{PREFIX}:") and ref.count(":") >= 2:
            claimed.setdefault(ref.split(":")[1], None)
    trusted = _jwks(issuer_keys)
    return [_check_one(mandate_id, rs, trusted, credits, given) for mandate_id in claimed]


def _as_dict(r: Receipt | dict | str | bytes) -> dict:
    if isinstance(r, dict):
        return r
    if isinstance(r, (bytes, str)):
        return json.loads(r)
    return r.to_dict()


def _jwks(keys: JWK | JWKSet | Iterable[JWK | JWKSet]) -> list:
    """The trusted issuer keys, as a list of JWKs (from a JWK, a JWKSet, or a list)."""
    from jwcrypto.jwk import JWK, JWKSet

    if isinstance(keys, JWK):
        return [keys]
    if isinstance(keys, JWKSet):
        return list(keys["keys"])
    return [k for item in keys for k in _jwks(item)]


def _check_one(
    mandate_id: str, rs: list[dict], trusted: list, credits: dict | None = None, given: dict[str, str] | None = None
) -> MandateReport:
    require_sdk("check_chain")  # only for a chain that has a mandate to check
    return _MandateCheck(mandate_id, rs, credits, given or {}).run(trusted)


class _MandateCheck:
    """One mandate checked across the receipts made under it: its violations, its flags (what money that came back
    outside Provo may explain), and the payments whose closed mandate wasn't there to check."""

    def __init__(self, mandate_id: str, rs: list[dict], credits: dict | None, given: dict[str, str]) -> None:
        from ap2.sdk.mandate import MandateClient

        self.mandate_id, self.credits, self.given = mandate_id, credits, given
        self.client = MandateClient()
        self.ours = sorted(ours(mandate_id, rs), key=lambda r: r["timestamps"]["createdAt"])
        self.refs = _beside.by_ref(given, rs)
        self.violations: list[tuple[str, str]] = []
        self.flags: list[tuple[str, str]] = []
        self.unchecked: list[str] = []
        self.spent = self.uses = 0  # in the mandate's minor units, and how many payments, so far
        self.last: float | None = None  # when the last one was made

    def report(
        self,
        issuer: str | None = None,
        spent: dict | None = None,
        left: dict | None = None,
        uses: int = 0,
        checked: Sequence[str] = (),
    ) -> MandateReport:
        return MandateReport(
            self.mandate_id,
            issuer,
            not self.violations,
            len(self.ours),
            spent,
            left,
            uses,
            self.violations,
            list(checked),
            self.flags,
            self.unchecked,
        )

    def run(self, trusted: list) -> MandateReport:
        self.violations += [
            (r["receiptId"], "ap2: the mandate given beside it isn't the one it carries")
            for r in self.ours
            if _beside.conflicting(r, self.given)
        ]
        found = self._open_mandate(trusted)
        if found is None:
            return self.report()
        om, issuer, root = found  # root: the key that signed it, where every closed mandate's chain starts
        currency = own_currency(om)
        present = {type(c).__name__ for c in om.constraints}
        for r in self.ours:
            self._payment(r, om, root, currency)
        named = next((c for c in om.constraints if type(c).__name__ == "Budget"), None)
        budget = cast("Budget | None", named)  # the one told by its name
        left = money_of(max(budget_minor(budget) - self.spent, 0), currency) if budget is not None else None
        checked = [c for c in (*MONEY_LIMITS, *SIGNED_LIMITS) if c in present] + ["the mandate's dates (iat, exp)"]
        return self.report(issuer, money_of(self.spent, currency) if currency else None, left, self.uses, checked)

    def _open_mandate(self, trusted: list) -> tuple[Any, str, Any] | None:
        """Return (the open mandate, its issuer, the key that signed it), from the receipts or beside them.

        None when the first one presented doesn't hash to `mandateRef` or isn't signed by a trusted issuer
        (recorded as a violation), or when nothing carries it (every payment is then unchecked)."""
        from ap2.sdk.generated.open_payment_mandate import OpenPaymentMandate
        from ap2.sdk.utils import compute_sha256_b64url

        for r in self.ours:
            presented = _beside.presented(r, self.given, self.refs)
            if not presented:
                continue
            # the open half, as issued: an SD-JWT ends in "~" (without it, AP2 reads a key binding that isn't there)
            opened = presented.split("~~")[0].rstrip("~") + "~"
            if compute_sha256_b64url(opened.split("~")[0]) != self.mandate_id:
                self.violations.append((r["receiptId"], "ap2: its mandate isn't the one its mandateRef names"))
                continue
            kid = key_id(opened)
            for key in sorted(trusted, key=lambda k: k.get("kid") != kid):  # the named key first
                try:
                    om = verified(self.client, opened, key, OpenPaymentMandate)
                except Exception:  # noqa: S112 (not this key: the next)
                    continue
                return om, key.get("kid") or "(no kid)", key
            self.violations.append((r["receiptId"], "ap2: its mandate isn't signed by an issuer you trust"))
            return None
        self.unchecked += [r["receiptId"] for r in self.ours]
        return None

    def _payment(self, r: dict, om: Any, root: Any, currency: str | None) -> None:
        """Check one payment that moved money against the mandate's limits and dates, then its closed mandate."""
        status, rid = r["outcome"]["status"], r["receiptId"]
        if status not in COUNTED:
            return  # `failed`, `policy_blocked`, `cancelled`: nothing moved
        charged = r.get("amountSettled") if status == "settled" else r["intent"].get("maxMoney")
        if not charged:
            return
        m, why = to_minor(charged, currency)
        if m is None:
            self.violations.append((rid, str(why)))
            return
        net = m
        back = (self.credits or {}).get(rid)
        if back and status == "settled":  # what came back on it outside Provo (provo.check_refunds): the budget's
            net = max(m - (to_minor(back, currency)[0] or 0), 0)
        at = parse_rfc3339(r["timestamps"]["createdAt"])
        if om.exp is not None and at.timestamp() > om.exp:
            self.violations.append((rid, "ap2: paid after the mandate expired"))
        if om.iat is not None and at.timestamp() < om.iat - 300:
            self.violations.append((rid, "ap2: paid before the mandate was issued"))
        self._money_limits(r, om, m, net, at, currency or str(charged["currency"]).upper())
        self.spent, self.uses, self.last = self.spent + net, self.uses + 1, at.timestamp()
        self._closed(r, om, root, at)

    def _money_limits(self, r: dict, om: Any, m: int, net: int, at: datetime, in_currency: str) -> None:
        """Check the open mandate's money limits, as of the payments before this one.

        A later refund gives the budget money back; it doesn't shrink what one payment charged."""
        from ap2.sdk.constraints import MandateContext, create_payment_evaluator
        from ap2.sdk.generated.payment_mandate import PaymentMandate
        from ap2.sdk.generated.types.amount import Amount
        from ap2.sdk.generated.types.merchant import Merchant
        from ap2.sdk.generated.types.payment_instrument import PaymentInstrument

        rid = r["receiptId"]
        common = {
            "transaction_id": r["idempotencyKey"],
            "payee": Merchant(id="-", name="-"),
            "payment_instrument": PaymentInstrument(id="-", type="-"),
            "execution_date": execution_date(om, at),
        }
        charged_in_full = PaymentMandate(**common, payment_amount=Amount(amount=m, currency=in_currency))
        after_credit = PaymentMandate(**common, payment_amount=Amount(amount=net, currency=in_currency))
        context = MandateContext(total_amount=self.spent, total_uses=self.uses, last_used_date=self.last)
        for c in om.constraints:
            if type(c).__name__ not in MONEY_LIMITS:
                continue
            payment = after_credit if type(c).__name__ == "Budget" else charged_in_full
            found = [(rid, "ap2: " + v) for v in create_payment_evaluator(c, context).evaluate(payment)]
            if type(c).__name__ == "Budget" and self.credits is None:  # money may have come back outside Provo
                self.flags.extend(
                    (i, f"{why}: unless money came back outside Provo (provo.check_refunds)") for i, why in found
                )
            else:
                self.violations.extend(found)

    def _closed(self, r: dict, om: Any, root: Any, at: datetime) -> None:
        """Check what the agent signed for this payment.

        That is its closed mandate, chained to the open mandate's key and within its signed limits."""
        from ap2.sdk.constraints import create_payment_evaluator
        from ap2.sdk.generated.payment_mandate import PaymentMandate
        from ap2.sdk.utils import compute_sha256_b64url

        rid = r["receiptId"]
        presented = _beside.presented(r, self.given, self.refs)
        if not presented:
            self.unchecked.append(rid)
            return
        try:
            payloads = hops(
                self.client,
                presented,
                lambda token: root,
                expected_nonce=r["idempotencyKey"],
                current_time=int(at.timestamp()),
            )
            closed = PaymentMandate.model_validate(payloads[-1])
        except Exception as e:
            self.violations.append((rid, f"ap2: its closed mandate doesn't check out: {e}"))
            return
        if (
            compute_sha256_b64url(self.client.get_closed_mandate_jwt(presented))
            != str(r["intent"]["mandateRef"]).split(":", 2)[2]
        ):
            self.violations.append((rid, "ap2: its closed mandate isn't the one its mandateRef names"))
            return
        for c in om.constraints:
            if type(c).__name__ in SIGNED_LIMITS:
                self.violations += [(rid, "ap2: " + v) for v in create_payment_evaluator(c).evaluate(closed)]
