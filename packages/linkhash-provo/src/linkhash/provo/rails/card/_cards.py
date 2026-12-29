"""Pay with a card inside a `payment()` block, whoever issued it.

The card is one your agent issued (`paying_with`, read-only), or one Provo issues or limits for you through your
client (`issue`, `use`). The issuer's adapter only reads and writes the issuer's own objects.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from decimal import ROUND_DOWN, localcontext
from typing import TYPE_CHECKING, cast

from linkhash.core.times import now_rfc3339

from ..._internal._caps import Cap
from ..._internal._caps import over as _over
from ..._internal._policy import attached
from ..._internal.block._deciding import authorize, deny
from ..._internal.block._errors import OnePaymentPerBlock
from ..._internal.block._receipts import fiat, iso_decimals
from ..._internal.block._refusing import refusal
from ..._internal.block._state import claim, current, governed
from ..._internal.picking._marks import mark
from ...spec.models import EXACT, Money
from ._common import RAIL, CardView, _decimal, lock_rank, log
from ._issuer import Issuer
from ._receipt import _Receipts, terms

if TYPE_CHECKING:
    from collections.abc import Sequence

    from linkhash.core.signing import RecordSigner

    from ..._internal._policy import Policies
    from ..._internal.block._block_state import BlockState
    from ...spec.quote import Quote
    from ._common import Charge


@dataclass(kw_only=True)
class IssuedCard:
    """A card Provo issued or limited for a purchase.

    The number and CVC are for your agent's checkout only. Provo never records them.

    Attributes:
        id: The issuer's card id.
        last4: The card number's last four digits.
        exp_month: The expiry month.
        exp_year: The expiry year.
        number: The full card number, or None when it wasn't revealed.
        cvc: The card's CVC, or None when it wasn't revealed.
    """

    id: str
    last4: str
    exp_month: int
    exp_year: int
    number: str | None = None
    cvc: str | None = None

    def __repr__(self) -> str:
        return f"IssuedCard({self.id}, last4={self.last4})"


class Cards(_Receipts):
    """The card rail through one issuer, as each issuer's `attach()` returns it.

    Each method that pays works inside a `payment()` block and pays for that block's one purchase. When the block ends,
    Provo reads the card's charges made during the block and writes the receipt.

    Args:
        signer: The key that signs the receipts.
        issuer: The issuer's adapter.
        caps: The card rail's own cap per payment, by currency, or None for none.
        policy: What decides every purchase: what `provo.policy()` returned, a list of policies in the order they
            decide, or `provo.NO_POLICY`. Required.
    """

    def __init__(self, signer: RecordSigner, issuer: Issuer, caps: Cap | None = None, *, policy: Policies) -> None:
        self.signer, self.issuer, self.caps = signer, issuer, caps  # caps: the card rail's own, per currency
        self.policies = attached(policy, "Cards")
        mark(self, RAIL, sync=True)  # for provo.discover: a card is the caller's say
        self._lock, self._in_use = threading.Lock(), set()  # cards paying in an open block

    def quote(self) -> Quote:
        """Return an unsupported quote: a card can't ask the merchant's price.

        The quote's error is `unsupported_capability`. Pay without a quote: the card's spending limit is the most a
        purchase can charge, and your policies check it first.

        Returns:
            A `Quote` with status `unsupported`.
        """
        from ...spec.outcome import ErrorCode
        from ...spec.quote import Quote, QuoteStatus, quote_error

        why = "a card can't ask the merchant's price; its spending limit is the most it can charge"
        return Quote(
            status=QuoteStatus.UNSUPPORTED, rail=RAIL, error=quote_error(ErrorCode.UNSUPPORTED_CAPABILITY, why)
        )

    def paying_with(
        self,
        card_id: str,
        *,
        merchant: str | None = None,
        merchant_id: str | None = None,
        url: str | None = None,
        keep_open: bool = False,
    ) -> dict | None:
        """Pay this `payment()` block's one purchase with a card your agent issued.

        Call it before the agent hands the card to the merchant. Provo reads the card: it must be active, and its
        smallest spending limit is the most the purchase can charge (the receipt's `intent.maxMoney`). Your policies
        check that amount before the card is used.

        Provo checks only the card's state and limit, never which merchants it can pay. Lock the card to its merchant as
        tightly as your issuer allows before you pass it. A card that isn't locked is still used, with a warning in the
        log. One open block per card at a time.

        Args:
            card_id: The issuer's id for the card.
            merchant: The merchant's name, for the receipt's `intent.to`.
            merchant_id: The merchant's id, for the receipt's `intent.to`.
            url: The merchant's checkout or site, which a policy's merchant allowlist matches.
            keep_open: The merchant charges later, so a block with no charge yet is `pending`, not `cancelled`.

        Returns:
            The most the card can charge, as a `Money` dict, or None if the card has no limit.

        Raises:
            ValueError: `card_id` isn't one of the issuer's card ids.
            RuntimeError: Called outside a `payment()` block, the card isn't active, its charges can't be read, or it is
                paying in another open block.
            OnePaymentPerBlock: The block already has a payment.
            PolicyBlocked: A policy or the card rail's cap refused the purchase.
        """
        self.issuer.check_card_id(card_id)
        state = current()
        if state is None:
            raise RuntimeError("call paying_with inside a payment() block: the card pays for that block's one purchase")
        if state.card or state.owner not in (None, self):
            raise OnePaymentPerBlock("one payment per payment() block: the card isn't used")
        card = self.issuer.card(card_id)  # raises if the issuer can't tell: nothing is recorded
        if not card.active:
            raise RuntimeError(f"card {card_id} is {card.state}, not active: activate it first")
        since = int(time.time()) - 60  # this block's charges: from about now, minus those already there
        before = self.charges_since(card_id, since=since)
        if before is None:
            raise RuntimeError(f"couldn't read card {card_id}'s charges, so this purchase couldn't be told apart")
        with self._lock:
            if card_id in self._in_use:
                raise RuntimeError(f"card {card_id} is paying in another open payment() block")
            self._in_use.add(card_id)
        try:
            return self._pay_with(state, card, card_id, (merchant, merchant_id, url), keep_open, since, before)
        except BaseException:  # refused, or the check failed: the card is free again
            with self._lock:
                self._in_use.discard(card_id)
            raise

    def _pay_with(
        self,
        state: BlockState,
        card: CardView,
        card_id: str,
        who: tuple[str | None, str | None, str | None],
        keep_open: bool,
        since: int,
        before: list[Charge],
    ) -> dict | None:
        merchant, merchant_id, url = who
        claim(state, self)
        max_money = fiat(card.limit_minor, card.currency) if card.limit_minor and card.currency else None
        state.card_request = {
            "currency": card.currency,
            "limitMinor": card.limit_minor,
            "categories": ",".join(card.categories) if card.categories else None,
            "cardholder": card.holder,
            "merchant": merchant,
            "merchant_id": merchant_id,
            "url": url,
            "keep_open": keep_open,
            "max_money": max_money,
        }
        over_cap = _over(self.caps, max_money, "the card rail")
        if over_cap:
            refused = deny(state, over_cap)
        elif governed(state) and max_money is None:
            refused = deny(state, "the card has no spending limit, so the most it can charge is unknown: set one")
        else:
            to, offer = terms(state.card_request)
            refused = (
                authorize(  # the policies, at the card's limit: the most it can be charged
                    state,
                    max_money,
                    rail=RAIL,
                    signer=self.signer,
                    to=to,
                    offer=offer,
                    payee_id=merchant_id or merchant,
                    payee_name=merchant or merchant_id,
                    instrument={"id": f"card:{card.holder}", "type": RAIL},
                )
                if max_money is not None
                else None
            )
        if refused:
            raise refusal(state)  # the card must not be used for this purchase
        _warn_unlocked(self.issuer, card)
        state.card = {"id": card_id, "last4": card.last4, "since": since, "before": {c.id for c in before}}
        state.submitted_at = now_rfc3339()
        return max_money

    def issue(
        self,
        max_money: Money,
        *,
        merchant: str | None = None,
        merchant_id: str | None = None,
        url: str | None = None,
        categories: list[str] | None = None,
        keep_open: bool = False,
        reveal: bool = True,
    ) -> IssuedCard:
        """Issue a virtual card for this `payment()` block's one purchase.

        This writes to the issuer, so it needs `issuing=True` at attach time. The card is limited to `max_money` in all,
        in that currency. A retry with the same idempotency key gets the same card. The card is capped, not locked to a
        merchant: lock it with your issuer's own controls before the agent hands it over.

        Args:
            max_money: The most the card may charge in all.
            merchant: The merchant's name, for the receipt's `intent.to`.
            merchant_id: The merchant's id, for the receipt's `intent.to`.
            url: The merchant's checkout or site, which a policy's merchant allowlist matches.
            categories: The issuer's merchant categories the card may pay, if given.
            keep_open: The merchant charges later, so a block with no charge yet is `pending`, not `cancelled`.
            reveal: Fetch the card's number and CVC to pay with.

        Returns:
            The issued card.

        Raises:
            ValueError: Issuing isn't set up, or the issuer can't issue a card in that currency or with those
                categories.
            RuntimeError: Called outside a `payment()` block.
            OnePaymentPerBlock: The block already has a payment.
            PolicyBlocked: A policy or the card rail's cap refused the purchase.
        """
        if self.issuer.holder is None:
            raise ValueError(f"issuing a {self.issuer.label} card needs a holder: see attach()")
        self.issuer.check_issue(max_money.currency, categories)
        who = (merchant, merchant_id, url)
        state, minor = self._request(max_money, who, categories, keep_open, "no card was issued")
        try:
            card = self.issuer.create(
                minor=minor, currency=max_money.currency.lower(), categories=categories, key=state.key
            )
        except Exception as e:
            state.card_error = e
            raise
        state.card = {"id": card.id, "last4": card.last4}
        assert state.card_request is not None  # set as it was decided
        state.card_request["cardholder"] = card.holder  # as the issuer says it issued it
        state.submitted_at = now_rfc3339()
        _warn_unlocked(self.issuer, card)
        return self._issued(card, reveal)

    def use(
        self,
        card_id: str,
        max_money: Money,
        *,
        merchant: str | None = None,
        merchant_id: str | None = None,
        url: str | None = None,
        categories: list[str] | None = None,
        keep_open: bool = False,
        reveal: bool = True,
    ) -> IssuedCard:
        """Pay this `payment()` block's one purchase with a card you issued before, limited to this purchase.

        This writes to the issuer, so it needs `issuing=True` at attach time. Provo sets the card's limit to at most
        `max_money` per charge (and to `categories`, if given) and makes sure it's active. The receipt counts only the
        charges made on the card during this block. It sets no merchant lock. One open block per card at a time.

        Args:
            card_id: The issuer's id for the card.
            max_money: The most the card may charge per charge.
            merchant: The merchant's name, for the receipt's `intent.to`.
            merchant_id: The merchant's id, for the receipt's `intent.to`.
            url: The merchant's checkout or site, which a policy's merchant allowlist matches.
            categories: The issuer's merchant categories the card may pay, if given.
            keep_open: The merchant charges later, so a block with no charge yet is `pending`, not `cancelled`.
            reveal: Fetch the card's number and CVC to pay with.

        Returns:
            The card, limited to this purchase.

        Raises:
            ValueError: The attach is read-only, `card_id` isn't the issuer's, or the issuer can't limit a card that
                way.
            RuntimeError: Called outside a `payment()` block, the card's charges can't be read, or it is paying in
                another open block.
            OnePaymentPerBlock: The block already has a payment.
            PolicyBlocked: A policy or the card rail's cap refused the purchase.
        """
        self.issuer.check_card_id(card_id)
        if self.issuer.holder is None:  # attached read-only: use() would set the card's limit and status
            raise ValueError(
                f"using a {self.issuer.label} card writes to it (its limit and status), and this attach is "
                "read-only: see attach(), or pay with paying_with(), which only reads"
            )
        self.issuer.check_issue(max_money.currency, categories)
        with self._lock:
            if card_id in self._in_use:
                raise RuntimeError(f"card {card_id} is paying in another open payment() block")
            self._in_use.add(card_id)
        try:
            state, minor = self._request(
                max_money, (merchant, merchant_id, url), categories, keep_open, "the card wasn't used"
            )
            state.card_reused = card_id
            since = int(time.time()) - 60  # this block's charges: from about now, minus those already there
            opened_first = getattr(self.issuer, "read_once_limited", False)
            before = None if opened_first else self._already_there(card_id, since)
            try:
                card = self.issuer.limit_to(card_id, minor=minor, categories=categories)
                if before is None:  # still none of this purchase's: the agent isn't told to pay until this returns
                    before = self._read_or_close(card_id, since)
            except Exception as e:
                state.card_error = e
                raise
        except BaseException:
            with self._lock:
                self._in_use.discard(card_id)
            raise
        state.card = {
            "id": card.id,
            "last4": card.last4,
            "since": since,
            "before": {c.id for c in before},
            "reused": True,
        }
        state.submitted_at = now_rfc3339()
        _warn_unlocked(self.issuer, card)
        return self._issued(card, reveal)

    def _already_there(self, card_id: str, since: int) -> list[Charge]:
        """The charges a card has before this purchase, which aren't this purchase's."""
        before = self.charges_since(card_id, since=since)
        if before is None:
            raise RuntimeError(f"couldn't read card {card_id}'s charges, so this purchase couldn't be told apart")
        return before

    def _read_or_close(self, card_id: str, since: int) -> list[Charge]:
        """The charges a card has already, read once it is open for this purchase. It is closed when they can't be."""
        try:
            return self._already_there(card_id, since)
        except RuntimeError:
            self.cancel(card_id)
            raise

    def cancel(self, card_id: str) -> bool:
        """Cancel a card for good, so nothing more can be charged on it.

        Provo never cancels a card on its own.

        Args:
            card_id: The issuer's id for the card.

        Returns:
            Whether the issuer took the cancellation.
        """
        try:
            self.issuer.close(card_id)
            return True
        except Exception:
            log.exception("couldn't cancel card %s", card_id)
            return False

    def _issued(self, card: CardView, reveal: bool) -> IssuedCard:
        # a card its issuer just issued or limited has its last four digits and its expiry
        last4, exp_month, exp_year = cast("str", card.last4), cast("int", card.exp_month), cast("int", card.exp_year)
        issued = IssuedCard(id=card.id, last4=last4, exp_month=exp_month, exp_year=exp_year)
        if reveal:
            issued.number, issued.cvc = self.issuer.reveal(card.id)
        return issued

    def _request(
        self,
        max_money: Money,
        who: tuple[str | None, str | None, str | None],
        categories: Sequence[str] | None,
        keep_open: bool,
        not_done: str,
    ) -> tuple[BlockState, int]:
        """Claim the block for this purchase, record what it's for, and check the policies at its maximum."""
        merchant, merchant_id, url = who
        state = current()
        if state is None:
            raise RuntimeError("issue or use a card inside a payment() block: it pays for that block's one purchase")
        if state.card or state.owner not in (None, self):
            raise OnePaymentPerBlock(f"one payment per payment() block: {not_done}")
        claim(state, self)
        decimals = iso_decimals(max_money.currency)
        if decimals is None:
            raise ValueError("max_money must be in an ISO 4217 currency (e.g. Money('1180.00', 'USD'))")
        max_money = Money(max_money.amount, max_money.currency.upper())  # ISO 4217's form, as the charges say it
        # rounded down: the card's limit never exceeds max_money (and 0 would mean no limit at all)
        with localcontext(EXACT):  # whatever precision the host set
            minor = int((_decimal(max_money.amount) * (10**decimals)).to_integral_value(rounding=ROUND_DOWN))
        if minor <= 0:
            raise ValueError(
                f"max_money is less than one minor unit of {max_money.currency}: no card limit can be that low"
            )
        state.card_request = {
            "currency": max_money.currency.lower(),
            "limitMinor": minor,
            "categories": ",".join(categories) if categories else None,
            "merchant": merchant,
            "merchant_id": merchant_id,
            "url": url,
            "keep_open": keep_open,
            "max_money": max_money.to_dict(),
        }
        over_cap = _over(self.caps, max_money.to_dict(), "the card rail")
        if over_cap:
            deny(state, over_cap)
            raise refusal(state)  # no card is issued or used
        to, offer = terms(state.card_request)
        refused = authorize(  # the policies, at the card's limit: the most it can be charged
            state,
            max_money.to_dict(),
            rail=RAIL,
            signer=self.signer,
            to=to,
            offer=offer,
            payee_id=merchant_id or merchant,
            payee_name=merchant or merchant_id,
            instrument={"id": f"card:{self.issuer.holder}", "type": RAIL},
        )
        if refused:
            raise refusal(state)  # no card is issued or used
        return state, minor

    def charges_since(self, card_id: str, since: int | None = None) -> list | None:
        """Return the card's charges, oldest first, or None if the issuer can't be read.

        Args:
            card_id: The issuer's id for the card.
            since: Unix seconds; only charges made at or after it are returned. None for all of them.
        """
        try:
            return [c for c in self.issuer.charges(card_id, since) if since is None or (c.created or 0) >= since]
        except Exception:
            log.exception("couldn't list the card's charges")
            return None


def _warn_unlocked(issuer: Issuer, card: CardView) -> None:
    """Log a warning that a card not locked to a merchant is being handed over, and how to lock it."""
    if not card.merchant_locked:
        log.warning(
            "card %s (%s, ending %s) isn't locked to a merchant: whoever gets its details can charge it anywhere, up "
            "to its limit. %s See the developer guide, docs/rails/cards.md.",
            card.id,
            issuer.label,
            card.last4,
            issuer.lock_hint,
        )


def locked_first(choices: Sequence[tuple[Cards, str]]) -> list[tuple[Cards, str]]:
    """Order the cards that may pay, the most locked first, as `pay()` tries them.

    Only active cards are kept. A card locked to a merchant comes first, then a single-use card, then the lowest
    spending limit (no limit last), the sooner expiry, and a card narrowed to merchant categories or countries.
    Equal cards keep the order given. Limits are compared only when they are all in one currency. If a card is
    declined or refused with nothing moved, `pay()` tries the next. Reads each card and writes nothing.

    Args:
        choices: `(cards, card_id)` pairs, each with the `Cards` that `attach()` returned for its issuer.

    Returns:
        The active cards as `(cards, card_id)` pairs, most locked first.

    Raises:
        ValueError: No card is given, or a card id isn't its issuer's.
        RuntimeError: None of the cards is active.
    """
    if not choices:
        raise ValueError("card: name the card that pays, or the cards that may")
    read = []
    for cards, card_id in choices:
        cards.issuer.check_card_id(card_id)
        read.append((cards, card_id, cards.issuer.card(card_id)))  # raises if the issuer can't tell
    active = [one for one in read if one[2].active]
    if not active:
        states = ", ".join(f"{card_id} is {view.state}" for _, card_id, view in read)
        raise RuntimeError(f"none of the cards given is active ({states}): activate one first")
    by_limit = len({one[2].currency for one in active if one[2].limit_minor is not None}) <= 1
    ranked = sorted(active, key=lambda one: lock_rank(one[2], by_limit=by_limit))  # stable: equals as given
    if len(read) > 1:
        order = ", ".join(f"{card_id} ({cards.issuer.label})" for cards, card_id, _ in ranked)
        log.info("card: of the %d given, the active ones, most locked first: %s", len(read), order)
    return [(cards, card_id) for cards, card_id, _ in ranked]


def most_locked(choices: Sequence[tuple[Cards, str]]) -> tuple[Cards, str]:
    """Return the card `pay()` tries first: the first of `locked_first(choices)`.

    Args:
        choices: `(cards, card_id)` pairs, each with the `Cards` that `attach()` returned for its issuer.

    Raises:
        ValueError: No card is given, or a card id isn't its issuer's.
        RuntimeError: None of the cards is active.
    """
    return locked_first(choices)[0]
