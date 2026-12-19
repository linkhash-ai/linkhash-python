"""Going through pay()'s options one by one: what to try next, when to stop, and what a quote chose.

Shared by pay() and apay()."""

from __future__ import annotations

import dataclasses
import logging
from datetime import UTC, datetime
from enum import Enum
from typing import TYPE_CHECKING

from linkhash.core.times import parse_rfc3339

from ...spec._holds import moved_though_failed
from ...spec.names import Rail
from ...spec.quote import Quote, QuoteStatus
from .._options import URL_RAILS, CardOption, CheckoutOption, Http, rail_of
from ..picking._cards import cards_in_lock_order
from ..picking._offers import NoRailOffered, offered_by
from ..picking._one import OnePayment
from ._parts import Plan, QuoteNotPayable, _option_kwargs

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from ...mandates.ap2 import Mandate
    from .._ceiling import Ceiling
    from .._options import PaymentOption
    from .._policy import Policy
    from ..block._errors import PolicyBlocked
    from ..block._payment import Payment
    from ..picking._marks import RailsGiven


log = logging.getLogger("linkhash.provo")


def _quoted(
    to: Quote,
    options: PaymentOption | Sequence[PaymentOption] | None,
    mandates: Mandate | Sequence[Mandate] | None,
    policy: Policy | Sequence[Policy] | None,
) -> Quote:
    """Return the quote pay(q) was given, checked to be payable and unexpired.

    It was chosen under its own options, mandates and policies, so the call may not give others."""
    if options is not None or mandates is not None or policy is not None:
        raise TypeError("pay(q) pays what the quote chose, under its own options, mandates and policy: drop them")
    _plan(to)  # made by quote()
    if not to.payable:
        raise QuoteNotPayable(f"this quote can't be paid: {_why(to)}")
    if _expired((to.offer or {}).get("expires")):
        raise QuoteNotPayable("this quote has expired: quote again")
    return to


def _expired(expires: object) -> bool:
    """Whether the offer's expiry, as the seller wrote it, has passed.

    An expiry that isn't an RFC 3339 time with an offset can't be read without guessing its time zone, so it is
    left to the seller, who wrote it, to enforce."""
    if not isinstance(expires, str) or not expires:
        return False
    try:
        return parse_rfc3339(expires) <= datetime.now(UTC)
    except ValueError:
        return False


def _plan(q: Quote) -> Plan:
    """What quote() chose to pay, which only it makes."""
    if not isinstance(q.plan, Plan):
        raise QuoteNotPayable("this quote wasn't made by quote(): pay(q) pays only what quote() returned")
    return q.plan


def _why(q: Quote) -> str:
    if q.error is not None:
        return f"{q.status}: {q.error.message or q.error.code}"
    verdict = q.verdict or {}
    if verdict.get("kind") == "deny":
        return "refused: " + ", ".join(r for d in verdict["decisions"] for r in d.get("reasons") or [])
    return str(q.status)


def _quote_args(q: Quote) -> tuple[Http, dict]:
    """Return the request and the one-option payment arguments for pay(q).

    The arguments carry the quote's option, mandates and policies. The quoted price becomes a ceiling checked
    before the policies, so a higher price is price_exceeded. For the URL rails they also carry the merchant's
    answer the quote read, whose terms are signed without asking again."""
    from .._ceiling import Ceiling

    plan = _plan(q)
    policies = list(plan.policies)
    if q.status is QuoteStatus.OFFERED and q.offer:
        policies.insert(0, Ceiling(dict(q.offer["amount"])))
    kw = _option_kwargs(plan.option)
    if isinstance(plan.option, CheckoutOption) and q.checkout is not None:
        kw["checkout"] = q  # the checkout the quote opened: read again, then paid, never opened again
    if plan.answer is not None:
        kw["asked"] = (plan.answer, None)
    return plan.http, {"policy": policies, "mandate": plan.mandate, **kw}


def _moves_on(p: Payment) -> bool:
    """Whether to try the next option after an attempt that made a receipt.

    Only when it didn't pay, no money moved (MPP's push-mode refusal does move money), and the merchant answered.
    A merchant that didn't answer at all would not answer the next option either."""
    assert p.receipt is not None  # each caller's own check: only an attempt that made a receipt comes here
    r = p.receipt.to_dict()
    status = (r.get("outcome") or {}).get("status")
    if status not in ("failed", "policy_blocked", "cancelled") or moved_though_failed(r):
        return False
    return not (p.response.raw is None and p.error is not None)


def _no_checkout(checkout: dict | None, rail: str) -> str:
    """Say why the business opened no checkout to pay.

    Uses the business's own messages, or its answer's status. On UCP, when the SDK doesn't read the answer as a
    checkout, says what UCP's schema found wrong."""
    if rail == "ucp" and isinstance(checkout, dict) and checkout.get("id"):
        from ...rails import ucp

        _, why = ucp.read_checkout(checkout)
        if why is not None:
            return f"the business's reply isn't a UCP checkout ({why})"
    found = (checkout or {}).get("messages") or []
    said = "; ".join(str(m.get("content") or m.get("code")) for m in found if isinstance(m, dict) and m)
    status = (checkout or {}).get("status") or ((checkout or {}).get("ucp") or {}).get("status")
    return f"the business opened no checkout ({said or status or 'no checkout in its answer'})"


class _Tries:
    """One pay(to) call's attempts, in order: each option under one idempotency key, linked in one chain."""

    def __init__(
        self,
        req: Http,
        via: RailsGiven,
        options: tuple,
        key: str,
        prev_hash: str | None,
        hint: str,
        url_via: RailsGiven | None = None,
    ) -> None:
        self.req, self.via, self.options, self.key, self.prev, self.hint = req, via, options, key, prev_hash, hint
        self.url_via = url_via if url_via is not None else via  # the URL rails' clients (async: made once per call)
        self.asked: tuple | None = (
            None  # (response, error): the merchant's answer to one unpaid ask, for every URL rail
        )
        # each attempt that made a receipt: (its payment, the refusal it raised, or None)
        self.made: list[tuple[Payment, PolicyBlocked | None]] = []
        self.reasons: list[str] = []  # each option passed over, and why

    def pass_over(self, rail: str, why: str) -> None:
        self.reasons.append(f"{rail}: {why}")
        log.info("pay: %s isn't taken at %s (%s)%s", rail, self.req.url, why, self._next(rail))

    def each(self) -> Iterator[Rail | CheckoutOption | CardOption]:
        """Yield the options in turn, expanding a list of cards into one option per card, most locked down first.

        The list is expanded when its turn comes. A card's refusal, or a decline with nothing moved, leaves the
        next card to try, as with any option."""
        at = 0
        while at < len(self.options):
            option = self.options[at]
            if _card_list(option):
                cards = [dataclasses.replace(option, card=card) for card in cards_in_lock_order(self.via, option.card)]
                self.options = (*self.options[:at], *cards, *self.options[at + 1 :])
                option = cards[0]
            yield option
            at += 1

    def _next(self, rail: str | None) -> str:
        """What the log says comes after this option: the next one, if any is left (a card, by its id)."""
        tried = [f"card {o.card}" if isinstance(o, CardOption) and o.card else str(rail_of(o)) for o in self.options]
        at = len(self.reasons) + len(self.made) - 1
        return f": trying {tried[at + 1]}" if 0 <= at < len(tried) - 1 else ""

    def not_named(self, rail: str) -> str | None:
        """Why the merchant's 402 doesn't take this URL rail, or None to try it.

        None also when the answer isn't a 402, so the attempt records what the merchant did."""
        response, error = self.asked or (None, None)
        if error is not None or response is None or response.status_code != 402:
            return None
        return None if rail in offered_by(response) else "the merchant's 402 doesn't name it"

    def asks_for_payment(self) -> bool:
        response, error = self.asked or (None, None)
        return error is None and response is not None and response.status_code == 402

    def one_payment(
        self,
        option: Rail | CheckoutOption | CardOption,
        policies: Sequence[Policy | Ceiling],
        held: Sequence[Mandate],
        agent_name: str | None,
    ) -> OnePayment:
        """What one option is paid with: this call's request, key and chain, and the option's own."""
        url_rail = rail_of(option) in URL_RAILS
        return OnePayment(
            url=self.req.url,
            via=self.url_via if url_rail else self.via,
            idempotency_key=self.key,
            prev_hash=self.prev,
            agent_name=agent_name,
            method=self.req.method,
            policy=list(policies),
            mandate=list(held) or None,
            asked=self.asked if url_rail else None,
            **_option_kwargs(option),
            **self.req.options(),
        )

    def made_one(self, p: Payment, refused: PolicyBlocked | None) -> bool:
        """Record an attempt that made a receipt; True to try the next option."""
        assert p.receipt is not None  # each caller's own check: only an attempt that made a receipt comes here
        self.made.append((p, refused))
        self.prev = (p.receipts or [p.receipt])[-1].receipt_hash
        moves_on = _moves_on(p)
        if moves_on:
            log.info("pay: %s %s at %s%s", p.rail, p.receipt.status, self.req.url, self._next(p.rail))
        return moves_on

    def receipts(self) -> list:
        return [r for p, _ in self.made for r in (p.receipts or [p.receipt])]

    def with_earlier(self, p: Payment) -> Payment:
        """p, ending the call, with every receipt the call made before it first (save them all, in order)."""
        if self.made:
            mine = list(p.receipts or ([p.receipt] if p.receipt is not None else []))
            p.receipts = [*self.receipts(), *mine]
        return p

    def result(self) -> Payment:
        """Return the last attempt that made a receipt, carrying every receipt the call made.

        Raises its refusal again if it was refused, and NoRailOffered if no option was taken."""
        if not self.made:
            response = (self.asked or (None, None))[0]
            tried = [str(rail_of(o)) for o in self.options]
            raise NoRailOffered(self.req.url, tried, offered_by(response), self.hint, self.reasons)
        last, refused = self.made[-1]
        last.receipts = self.receipts()
        last.receipt = last.receipts[-1]
        if refused is not None:
            refused.payment = last
            raise refused
        return last


def _not_opened(p: Payment) -> bool:
    """Whether an attempt has no receipt because the business opened no checkout.

    That counts as an option it doesn't take: it doesn't serve the protocol, refused the checkout, or the one named
    is closed. Any other attempt without a receipt ends the call."""
    return p.receipt is None and p.error is None and p.rail in ("ucp", "acp")


class NotGiven(Enum):
    """The marker for prev_hash left out of pay() or apay(), as distinct from None, which starts a chain.

    Leaving it out requires store= instead; with neither, the call raises TypeError."""

    NOT_GIVEN = "not given"

    def __repr__(self) -> str:
        return "NOT_GIVEN"


NOT_GIVEN = NotGiven.NOT_GIVEN


def _details(rails: RailsGiven, purpose: str | None) -> dict:
    """What a call's receipts carry besides the payment: the purpose, and, for rails from provo.setup(), the
    config's principal and the setup's `personal`, which turns the purpose into receipt content."""
    return {
        "purpose": purpose,
        "principal": getattr(rails, "principal", None),
        "personal": getattr(rails, "personal", None),
    }


def _at_most(to: str | Http | Quote) -> int | None:
    """The most of the seller's answer to read, from provo.http(url, max_bytes=...), or None for the default."""
    if isinstance(to, Http):
        return to.max_bytes
    if isinstance(to, Quote):
        try:
            return _plan(to).http.max_bytes
        except Exception:  # a quote that can't be paid says so where it is paid
            return None
    return None


def _card_list(option: object) -> bool:
    """Whether the option is a list of cards, provo.card([...]), which pay() tries one by one."""
    return isinstance(option, CardOption) and isinstance(option.card, tuple)
