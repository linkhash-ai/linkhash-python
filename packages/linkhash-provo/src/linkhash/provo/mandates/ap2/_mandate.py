"""A mandate while paying: verified when made, then reserving and counting each payment it decides."""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import TYPE_CHECKING, cast

from linkhash.core.times import parse_rfc3339

from ..._internal.block._mandate import _mandates, with_mandate
from ..._internal.block._state import close_block, open_block
from ._money import budget_minor, check_budget_currency, check_fiat, execution_date, money_of, own_currency, to_minor
from ._refs import PREFIX, ours
from ._sdk import hops, require_sdk, verified

if TYPE_CHECKING:
    from collections.abc import Iterable

    from ap2.sdk.generated.open_checkout_mandate import OpenCheckoutMandate
    from ap2.sdk.generated.open_payment_mandate import Budget, OpenPaymentMandate
    from jwcrypto.jwk import JWK

    from ..._internal.block._block_state import BlockState
    from ...spec.receipt import Receipt


log = logging.getLogger("linkhash.provo")


CLOSED_MANDATE_SECONDS = 600


class Mandate:
    """An open AP2 payment mandate, verified, and what has been spent under it. Make one with `mandate()`.

    Pass it to `provo.pay()` or `provo.quote()` (`mandates=`), or open it as a `with` block around `payment()`
    blocks. Either way the same object reserves and counts. Each payment it decides reserves its maximum while it
    runs, so payments running at the same time under one mandate can't overspend it together.
    """

    def __init__(
        self,
        token: str,
        issuer_key: JWK,
        agent_key: JWK,
        receipts: Iterable[Receipt | dict],
        checkout_mandate: str | None = None,
        credits: dict | None = None,
    ) -> None:
        from ap2.sdk.generated.open_payment_mandate import OpenPaymentMandate
        from ap2.sdk.mandate import MandateClient
        from ap2.sdk.utils import compute_sha256_b64url

        self.client, self.token, self.issuer_key, self.agent_key = MandateClient(), token, issuer_key, agent_key
        self.open = verified(self.client, token, issuer_key, OpenPaymentMandate)
        now = time.time()
        if self.open.exp is not None and self.open.exp <= now:  # AP2's verify doesn't check it
            raise ValueError("this AP2 mandate has expired")
        if self.open.iat is not None and self.open.iat > now + 300:
            raise ValueError("this AP2 mandate isn't valid yet (iat is in the future)")
        self._bound_to_agent(self.open, "this AP2 mandate")
        self.checkout_token, self.checkout_open = checkout_mandate or None, None
        self.checkout_hash: str | None = None  # what AP2's PaymentReference names the open checkout mandate by
        if checkout_mandate:  # the user's open checkout mandate: which shops, which items
            from ap2.sdk.generated.open_checkout_mandate import OpenCheckoutMandate
            from ap2.sdk.sdjwt.common import compute_sd_hash, parse_token

            opened = verified(
                self.client, checkout_mandate, issuer_key, OpenCheckoutMandate, "this AP2 checkout mandate"
            )
            if opened.exp is not None and opened.exp <= now:
                raise ValueError("this AP2 checkout mandate has expired")
            self._bound_to_agent(opened, "this AP2 checkout mandate")
            self.checkout_open, self.checkout_hash = opened, compute_sd_hash(parse_token(checkout_mandate))
        self.id = compute_sha256_b64url(token.split("~")[0])  # the open mandate's issuer-signed JWT
        self.currency = own_currency(self.open)
        check_fiat(self.open)
        check_budget_currency(self.open, self.currency)
        self.lock = threading.Lock()
        self.held: dict[str, int] = {}  # idempotency key -> reserved minor units, while a payment runs
        self.violations: list[str] = []  # charges above what was authorized (money already moved)
        self._spent, self._uses, self._last = 0, 0, None
        self.credits = dict(credits or {})  # receiptId -> money that came back on it outside Provo
        for r in ours(self.id, receipts or []):
            self._count(r)

    def __enter__(self) -> Mandate:
        """Decide the payments inside the block in the mandate's currency, until the block ends.

        Raises:
            ValueError: A mandate already open around this block counts the same currency.
        """
        open_block(_mandates, with_mandate(_mandates.get(), self))
        return self

    def covers(self, currency: str | None) -> bool:
        """Return whether this mandate counts a payment in `currency`: its own, or any for one with no money limit.

        Args:
            currency: The payment's currency.
        """
        return self.currency is None or str(currency or "").upper() == self.currency.upper()

    def __exit__(self, *exc: object) -> None:  # never swallows what the block raised
        close_block()

    def _bound_to_agent(self, opened: OpenPaymentMandate | OpenCheckoutMandate, what: str) -> None:
        bound = (opened.cnf or {}).get("jwk") or {}
        mine = json.loads(self.agent_key.export_public())
        if (bound.get("x"), bound.get("y")) != (mine.get("x"), mine.get("y")):
            raise ValueError(f"{what} is bound to another key (cnf): agent_key can't sign under it")

    def close_checkout(self, checkout_jwt: str) -> str:
        """Return the closed AP2 checkout mandate for one business-signed checkout, signed with the agent's key.

        It is chained to the open checkout mandate and checked first with AP2's own checks (allowed merchants and
        line items). `ucp.mandates()` calls this for you.

        Args:
            checkout_jwt: The business-signed checkout.

        Raises:
            MandateViolation: There is no open checkout mandate, it has expired, or it doesn't allow this checkout.
        """
        from ap2.sdk.checkout_mandate_chain import CheckoutMandateChain
        from ap2.sdk.generated.checkout_mandate import CheckoutMandate
        from ap2.sdk.utils import compute_sha256_b64url

        from ..._internal.block._errors import MandateViolation

        if self.checkout_token is None or self.checkout_open is None:
            raise MandateViolation("ap2: no open checkout mandate: pass checkout_mandate= to mandate()")
        now = int(time.time())
        if self.checkout_open.exp is not None and self.checkout_open.exp <= now:
            raise MandateViolation("ap2: the checkout mandate has expired")
        checkout_hash = compute_sha256_b64url(checkout_jwt)
        closed = CheckoutMandate(
            checkout_jwt=checkout_jwt, checkout_hash=checkout_hash, iat=now, exp=now + CLOSED_MANDATE_SECONDS
        )
        aud = _merchant_of(checkout_jwt)
        with self.lock:
            chain = self.client.present(
                holder_key=self.agent_key,
                mandate_token=self.checkout_token,
                payloads=[closed],
                nonce=checkout_hash,
                aud=aud,
            )
            payloads = hops(self.client, chain, self._key_provider, expected_aud=aud, expected_nonce=checkout_hash)
        problems = CheckoutMandateChain.parse(payloads).verify(
            expected_checkout_hash=checkout_hash, checkout_jwt=checkout_jwt
        )
        if problems:
            raise MandateViolation("ap2: " + "; ".join(problems))
        return chain

    # ---- what's spent -------------------------------------------------------------------

    @property
    def spent(self) -> dict | None:
        """What was charged under this mandate, plus what unresolved payments may have charged, in its currency.

        None for a mandate with no money limit, whose payments don't add up."""
        with self.lock:
            spent = self._spent
        return self._money(spent) if self.currency else None

    @property
    def uses(self) -> int:
        """How many payments have counted against this mandate."""
        with self.lock:
            return self._uses

    @property
    def left(self) -> dict | None:
        """What the mandate's Budget still allows, after what is spent and held; None without a Budget."""
        found = next((c for c in self.open.constraints if type(c).__name__ == "Budget"), None)
        budget = cast("Budget | None", found)  # the one told by its name
        if budget is None:
            return None
        with self.lock:  # what's spent and what's held, at one moment
            used = self._spent + sum(self.held.values())
        return self._money(max(budget_minor(budget) - used, 0))

    def _money(self, minor: int) -> dict:
        return money_of(minor, self.currency)

    def _minor(self, amount: dict) -> tuple[int | None, str | None]:
        """Return a money dict in the mandate currency's minor units (rounded up), or why it can't be counted."""
        return to_minor(amount, self.currency)

    def _count(self, r: dict) -> None:
        status = r["outcome"]["status"]
        if status == "settled" and r.get("amountSettled"):
            minor, why = self._minor(r["amountSettled"])
        elif status in ("settlement_unknown", "pending") and r["intent"].get("maxMoney"):
            minor, why = self._minor(r["intent"]["maxMoney"])
        else:
            return
        if minor is None:  # an amount it can't read: counting it as 0 would undercount
            raise ValueError(f"receipt {r['receiptId']}: {why}")
        back = self.credits.get(r["receiptId"])
        if back and status == "settled":  # what came back on it outside Provo (provo.check_refunds)
            minor_back, why = self._minor(back)
            if minor_back is None:
                raise ValueError(f"credit for {r['receiptId']}: {why}")
            minor = max(minor - minor_back, 0)
        self._spent += minor
        self._uses += 1
        when = (r.get("timestamps") or {}).get("createdAt")
        if when:
            ts = parse_rfc3339(when).timestamp()
            self._last = max(self._last or 0, ts)

    # ---- before each payment ------------------------------------------------------------

    def _key_provider(self, token: object) -> JWK:  # AP2's PublicKeyProvider: every chain's root is the issuer's
        return self.issuer_key

    # ---- after each payment -------------------------------------------------------------

    def _count_mine(self, state: BlockState, r: dict) -> None:
        if not str(r["intent"].get("mandateRef") or "").startswith(f"{PREFIX}:{self.id}:"):
            return
        self._count(r)
        reserved = state.mandate_reserved
        if r["outcome"]["status"] == "settled" and reserved is not None and r.get("amountSettled"):
            charged, _ = self._minor(r["amountSettled"])
            if charged is not None and charged > reserved:
                message = (
                    f"{r['receiptId']}: charged {r['amountSettled']['amount']} {r['amountSettled']['currency']}, "
                    f"above the {self._money(reserved)['amount']} {self.currency} authorized"
                )
                self.violations.append(message)
                log.warning("ap2 mandate %s: %s", self.id, message)


def mandate(
    open_mandate: str,
    *,
    issuer_key: JWK,
    agent_key: JWK,
    receipts: Iterable[Receipt | dict] = (),
    checkout_mandate: str | None = None,
    credits: dict | None = None,
) -> Mandate:
    """Return the user's open AP2 payment mandate, verified, with what the receipts say is already spent.

    The mandate decides the UCP checkouts under UCP's AP2 extension, in its own currency, after your policies. A
    checkout in another currency is refused; nothing is converted. `ucp.mandates()` sends the closed mandates to
    the business. Anywhere else a mandate doesn't apply.

    Args:
        open_mandate: The mandate the user's bank or agent provider issued: an SD-JWT bound (`cnf`) to the agent's
            AP2 key.
        issuer_key: The issuer's public key, as a jwcrypto JWK.
        agent_key: The agent's AP2 private key, as a jwcrypto JWK. It signs each closed mandate. It is not the
            receipt key.
        receipts: The receipts you keep, in any order. Those made under this mandate say what is already spent.
        checkout_mandate: The user's open AP2 checkout mandate (which shops, which items), from the same issuer, for
            checkouts that ask for one.
        credits: Money that came back on past payments outside Provo (refunds, won chargebacks), as
            `{receiptId: money dict}`, as `provo.check_refunds(...).credits()` gives it. The budget gets it back.

    Returns:
        The `Mandate`.

    Raises:
        ImportError: AP2's SDK isn't installed.
        ValueError: The mandate doesn't verify, has expired, isn't valid yet, or is bound to another key; an amount
            limit isn't in an ISO 4217 currency; or its Budget is in a currency without 2 decimals.
    """
    require_sdk("mandate()")
    return Mandate(open_mandate, issuer_key, agent_key, receipts, checkout_mandate, credits)


def mandate_counts(mandate: Mandate) -> str:
    """Return what the mandate counts, for a refusal's message, for example "USD"."""
    return "a mandate with no money limit" if mandate.currency is None else mandate.currency


def overlapping(mandate: Mandate, other: Mandate) -> str | None:
    """Return what both mandates would count, if anything; two such mandates can't be open together."""
    if mandate.currency is None or other.currency is None:
        return "every currency (a mandate with no money limit counts them all)"
    return mandate.currency if mandate.currency.upper() == other.currency.upper() else None


def mandate_authorizes(
    mandate: Mandate,
    state: BlockState,
    amount: dict,
    *,
    rail: str,
    payee_id: str | None,
    payee_name: str | None,
    payee_website: str | None,
    instrument: dict | None,
    reserve: bool = True,
) -> tuple[str | None, str, str | None]:
    """Return (refusal reason or None, mandateRef, closed mandate) for this payment's signed maximum.

    With `reserve=False` (for a quote) it only checks: nothing is held, and the closed mandate is never sent."""
    from ap2.sdk.constraints import MandateContext
    from ap2.sdk.generated.payment_mandate import PaymentMandate
    from ap2.sdk.generated.types.amount import Amount
    from ap2.sdk.generated.types.merchant import Merchant
    from ap2.sdk.generated.types.payment_instrument import PaymentInstrument
    from ap2.sdk.payment_mandate_chain import PaymentMandateChain
    from ap2.sdk.utils import compute_sha256_b64url

    minor, why = mandate._minor(amount)
    if minor is None:
        return why, f"{PREFIX}:{mandate.id}", None
    now = int(time.time())
    if mandate.open.exp is not None and mandate.open.exp <= now:
        return "ap2: the mandate has expired", f"{PREFIX}:{mandate.id}", None
    key = state.key
    transaction = state.transaction_id or key  # a signed checkout's hash, when there is one (AP2)
    instrument = instrument or {"id": rail, "type": rail}
    closed = PaymentMandate(
        transaction_id=transaction,
        payee=Merchant(
            id=str(payee_id or payee_name or "unknown"),
            name=str(payee_name or payee_id or "unknown"),
            website=payee_website,
        ),
        payment_amount=Amount(amount=minor, currency=mandate.currency or str(amount["currency"]).upper()),
        payment_instrument=PaymentInstrument(
            id=str(instrument["id"]),
            type=str(instrument.get("type") or rail),
            description=instrument.get("description"),
        ),
        execution_date=execution_date(mandate.open),
        iat=now,
        exp=now + CLOSED_MANDATE_SECONDS,
    )
    # the audience: your credential provider, as named to ucp.mandates(); a quote's, never sent, is the payee
    audience = state.mandate_for or closed.payee.id
    with mandate.lock:
        chain = mandate.client.present(
            holder_key=mandate.agent_key, mandate_token=mandate.token, payloads=[closed], nonce=key, aud=audience
        )
        ref = f"{PREFIX}:{mandate.id}:{compute_sha256_b64url(mandate.client.get_closed_mandate_jwt(chain))}"
        payloads = hops(mandate.client, chain, mandate._key_provider, expected_aud=audience, expected_nonce=key)
        context = MandateContext(
            total_amount=mandate._spent + sum(mandate.held.values()),
            total_uses=mandate._uses + len(mandate.held),
            last_used_date=mandate._last,
        )
        problems = PaymentMandateChain.parse(payloads).verify(
            expected_transaction_id=transaction,
            expected_open_checkout_hash=mandate.checkout_hash,
            mandate_context=context,
        )
        if problems:
            return "ap2: " + "; ".join(problems), ref, chain
        if not reserve:
            return None, ref, chain
        if key in mandate.held:
            return "ap2: a payment with this idempotency key is already running", ref, chain
        mandate.held[key] = minor
    state.mandate_minor = state.mandate_reserved = minor  # held (until released), and what was authorized
    return None, ref, chain


def count_mandate_block(mandate: Mandate, state: BlockState, receipts: Iterable[Receipt]) -> None:
    """Release the block's reservation, and count what its receipts (oldest first) say was charged."""
    with mandate.lock:
        reserved, state.mandate_minor = state.mandate_minor, None
        if reserved is not None:  # this block reserved it (and nothing gave it back)
            mandate.held.pop(state.key, None)
        for receipt in receipts:
            mandate._count_mine(state, receipt.to_dict())


def _merchant_of(checkout_jwt: str) -> str:
    """The checkout's merchant id (its payload's merchant.id), the closed checkout mandate's audience."""
    import base64

    try:
        body = checkout_jwt.split(".")[1]
        payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        return str((payload.get("merchant") or {}).get("id") or "ucp")
    except (ValueError, IndexError, AttributeError):
        return "ucp"
