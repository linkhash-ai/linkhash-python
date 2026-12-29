"""Lithic as a card issuer: its cards and transactions, read (and optionally written) through your client."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from ...._internal._header_key import header_key
from ....spec.outcome import ErrorCode
from .._common import CardView, Charge, _get, charge_ids, log

if TYPE_CHECKING:
    from collections.abc import Sequence

# Why Lithic declined, as outcome vocabulary codes, from the transaction's result. Results not listed stay
# counterparty_rejected, the vocabulary's default, on purpose: SUSPECTED_FRAUD, FRAUD_ADVICE and the like are Lithic's
# or the network's own decision. A merchant, category or country rule is counterparty_rejected too (the vocabulary's
# "merchant rule"). limit_exceeded is for an amount or velocity cap, which a wait resets; no wait lets a blocked
# merchant or category through.
DECLINES = {
    "INSUFFICIENT_FUNDS": ErrorCode.INSUFFICIENT_FUNDS,
    "INSUFFICIENT_FUNDS_PRELOAD": ErrorCode.INSUFFICIENT_FUNDS,
    "USER_TRANSACTION_LIMIT": ErrorCode.LIMIT_EXCEEDED,  # the card's (or account's) spend limit
    "UNAUTHORIZED_MERCHANT": ErrorCode.COUNTERPARTY_REJECTED,  # the card's own controls: a merchant lock
    "MERCHANT_BLACKLIST": ErrorCode.COUNTERPARTY_REJECTED,  # a merchant the program blocks
    "SINGLE_USE_RECHARGED": ErrorCode.LIMIT_EXCEEDED,  # a single-use card's one use
    "CARD_CLOSED": ErrorCode.CREDENTIAL_EXPIRED,
    "CARD_PAUSED": ErrorCode.CREDENTIAL_EXPIRED,
    "ACCOUNT_PAUSED": ErrorCode.CREDENTIAL_EXPIRED,
    "INACTIVE_ACCOUNT": ErrorCode.CREDENTIAL_EXPIRED,
    "INCORRECT_PIN": ErrorCode.CREDENTIAL_INVALID,
    "INVALID_CARD_DETAILS": ErrorCode.CREDENTIAL_INVALID,
    "BANK_CONNECTION_ERROR": ErrorCode.RAIL_UNAVAILABLE,
    "SWITCH_INOPERATIVE_ADVICE": ErrorCode.RAIL_UNAVAILABLE,
    "UNKNOWN_HOST_TIMEOUT": ErrorCode.RAIL_UNAVAILABLE,
    "IGNORED_TTL_EXPIRY": ErrorCode.TIMEOUT,  # Lithic couldn't process the authorization in time
}

# DECLINED is Lithic's catch-all, "a reason not captured by the other listed reasons": the reason is then in the
# authorization's events, each with a list of detailed_results.
DETAILED = {
    "INSUFFICIENT_FUNDS": ErrorCode.INSUFFICIENT_FUNDS,
    "INSUFFICIENT_FUNDING_SOURCE_BALANCE": ErrorCode.INSUFFICIENT_FUNDS,
    "CARD_SPEND_LIMIT_EXCEEDED": ErrorCode.LIMIT_EXCEEDED,
    "ACCOUNT_DAILY_SPEND_LIMIT_EXCEEDED": ErrorCode.LIMIT_EXCEEDED,
    "ACCOUNT_MONTHLY_SPEND_LIMIT_EXCEEDED": ErrorCode.LIMIT_EXCEEDED,
    "ACCOUNT_LIFETIME_SPEND_LIMIT_EXCEEDED": ErrorCode.LIMIT_EXCEEDED,
    "PROGRAM_CARD_SPEND_LIMIT_EXCEEDED": ErrorCode.LIMIT_EXCEEDED,
    # a conditional auth rule's decline, whatever the rule checks (Lithic's sandbox names an amount cap's and a
    # merchant rule's alike): an amount cap's here, and LithicIssuer reads the rule that declined to tell (_named_by)
    "AUTH_RULE": ErrorCode.LIMIT_EXCEEDED,
    "AUTH_RULE_ALLOWED_COUNTRY": ErrorCode.COUNTERPARTY_REJECTED,  # country and category rules: merchant rules
    "AUTH_RULE_ALLOWED_MCC": ErrorCode.COUNTERPARTY_REJECTED,
    "AUTH_RULE_BLOCKED_COUNTRY": ErrorCode.COUNTERPARTY_REJECTED,
    "AUTH_RULE_BLOCKED_MCC": ErrorCode.COUNTERPARTY_REJECTED,
    "UNAUTHORIZED_MERCHANT": ErrorCode.COUNTERPARTY_REJECTED,
    "MERCHANT_LOCKED_CARD_ATTEMPTED_ELSEWHERE": ErrorCode.COUNTERPARTY_REJECTED,
    "SINGLE_USE_CARD_REATTEMPTED": ErrorCode.LIMIT_EXCEEDED,
    # your program's own restriction (a merchant category it restricts): Lithic's sandbox sends it with
    # MERCHANT_BLACKLIST, or with its catch-all DECLINED
    "PROGRAM_USAGE_RESTRICTION": ErrorCode.COUNTERPARTY_REJECTED,
    "CARD_CLOSED": ErrorCode.CREDENTIAL_EXPIRED,
    "CARD_PAUSED": ErrorCode.CREDENTIAL_EXPIRED,
    "CARD_EXPIRED": ErrorCode.CREDENTIAL_EXPIRED,
    "CARD_NOT_ACTIVATED": ErrorCode.CREDENTIAL_EXPIRED,
    "ACCOUNT_PAUSED": ErrorCode.CREDENTIAL_EXPIRED,
    "ACCOUNT_INACTIVE": ErrorCode.CREDENTIAL_EXPIRED,
    "CARD_PIN_INCORRECT": ErrorCode.CREDENTIAL_INVALID,
    "PIN_BLOCKED": ErrorCode.CREDENTIAL_INVALID,
    "CARD_SECURITY_CODE_INCORRECT": ErrorCode.CREDENTIAL_INVALID,
    "CARD_EXPIRY_DATE_INCORRECT": ErrorCode.CREDENTIAL_INVALID,
    "CARD_INVALID": ErrorCode.CREDENTIAL_INVALID,
    "ADDRESS_INCORRECT": ErrorCode.CREDENTIAL_INVALID,
    "SCA_REQUIRED": ErrorCode.CREDENTIAL_INVALID,
    "CARDHOLDER_CHALLENGE_FAILED": ErrorCode.CREDENTIAL_INVALID,
    "LITHIC_SYSTEM_ERROR": ErrorCode.RAIL_UNAVAILABLE,
    "LITHIC_SYSTEM_RATE_LIMIT": ErrorCode.RAIL_UNAVAILABLE,
    "CUSTOMER_ASA_TIMEOUT": ErrorCode.TIMEOUT,  # your program's authorization webhook (ASA) didn't answer in time
}


def _decline(t: Any) -> tuple[str | None, ErrorCode]:
    """Return why Lithic declined a transaction, and its outcome vocabulary code.

    The transaction's result comes first. For Lithic's catch-all `DECLINED`, the newest event's detailed result that
    Provo knows is used, else the most specific reason Lithic gave, as `counterparty_rejected`.
    """
    result = _get(t, "result")
    if result in DECLINES:
        return result, DECLINES[result]
    detailed = [d for event in reversed(_get(t, "events") or []) for d in _get(event, "detailed_results") or []]
    for reason in detailed:
        if reason in DETAILED:
            return reason, DETAILED[reason]
    specific = next((r for r in detailed if r not in ("APPROVED", "DECLINED")), None)
    return specific or result, ErrorCode.COUNTERPARTY_REJECTED


_UUID_HEX = 32  # Lithic's tokens are UUIDs

# What Provo reads as a card's locks: the card types that lock it (MERCHANT_LOCKED: to the first merchant that
# charges it; SINGLE_USE: closed after one charge), and the auth rules in force on it. A rule locks the card to its
# merchants when it's Lithic's documented way to (its Conditional Action Rules): a conditional rule declining every
# authorization by one condition, the merchant's ID or descriptor IS_NOT_ONE_OF a list. A MERCHANT_LOCK naming
# merchants counts too: it's the rule Lithic writes on a MERCHANT_LOCKED card at its first charge.
# Any other conditional rule that declines by where the card pays narrows it: by merchant category, country (or
# whether it's domestic), or merchant; with more conditions, a rule declines only what matches them all.
LOCKING_TYPES = {"MERCHANT_LOCKED": "merchant_locked", "SINGLE_USE": "single_use"}
LOCKING_CONDITIONS = frozenset({("MERCHANT_ID", "IS_NOT_ONE_OF"), ("DESCRIPTOR", "IS_NOT_ONE_OF")})
NARROWING_ATTRIBUTES = frozenset({"MCC", "COUNTRY", "IS_DOMESTIC", "MERCHANT_ID", "DESCRIPTOR"})
CONDITIONAL_RULES = "https://docs.lithic.com/docs/conditional-action-rules"  # Lithic's own guide to them


# Lithic's SDK errors, by class name: a refused API key (rail_not_configured), and Lithic unavailable (rail_unavailable)
REFUSED_KEY = frozenset({"AuthenticationError", "PermissionDeniedError"})
UNAVAILABLE = frozenset({"APIConnectionError", "APITimeoutError", "RateLimitError", "InternalServerError"})


class LithicIssuer:
    """Lithic as a card issuer, read through your `lithic.Lithic` client.

    `attach()` makes one. Card limits are in USD, and new cards take no merchant categories here; limit them with a
    Lithic auth rule instead.

    Args:
        client: Your `lithic.Lithic` client.
        issuing: Let Provo issue cards and set their limits.
        account: The account token new cards go to. Without one, the program's default account.
    """

    name, label = "lithic", "Lithic"
    read_lag = 3.0  # a new transaction can take about a second to be listed
    refused_key, unavailable = REFUSED_KEY, UNAVAILABLE
    # Lithic's rule: a new auth rule is a draft, which only shadows, until it's promoted
    lock_hint = (
        "Lock it with a conditional auth rule on the card that declines every merchant but yours (MERCHANT_ID "
        f"IS_NOT_ONE_OF its ID), then promote it: Lithic makes each rule a draft first ({CONDITIONAL_RULES})."
    )

    def __init__(self, client: Any, *, issuing: bool = False, account: str | None = None) -> None:
        self.lithic, self.account, self.issuing = client, account, issuing

    @property
    def holder(self) -> str | None:
        """The account new cards go to (`"default"` for the program's default), or None without issuing."""
        return (self.account or "default") if self.issuing else None

    def check_card_id(self, card_id: str) -> None:
        """Raise ValueError unless `card_id` is one of this issuer's card ids.

        Args:
            card_id: The issuer's id for the card.
        """
        hexed = str(card_id).replace("-", "") if isinstance(card_id, str) else ""
        if len(hexed) != _UUID_HEX or not all(c in "0123456789abcdef" for c in hexed) or card_id.count("-") != 4:
            raise ValueError("card_id must be a Lithic card token (a UUID)")

    def check_issue(self, currency: str, categories: Sequence[str] | None) -> None:
        """Raise ValueError if this issuer can't issue or limit a card in this currency or to these categories.

        Args:
            currency: The card's currency.
            categories: The merchant categories the card would be limited to, if any.
        """
        if categories:
            raise ValueError("Lithic cards take no merchant categories here: limit them with a Lithic auth rule")
        if str(currency).upper() != "USD":
            raise ValueError("Lithic card limits are in USD: max_money must be in USD")

    def card(self, card_id: str) -> CardView:
        """Read a card, with what it's locked to.

        Args:
            card_id: The issuer's id for the card.

        Returns:
            The card.
        """
        return _card(self.lithic.cards.retrieve(card_id), self._rules(card_id))

    def _rules(self, card_id: str) -> list:
        """Read the auth rules bound to the card itself.

        If they can't be read, return none and log a warning. Rules only rank the card and shape the warning; they
        refuse nothing.
        """
        try:
            return list(self.lithic.auth_rules.v2.list(card_token=card_id))  # every page
        except Exception as e:
            log.warning("couldn't read Lithic card %s's auth rules (%s): taken as locked to no merchant", card_id, e)
            return []

    def charges(self, card_id: str, since: int | None) -> list[Charge]:
        """Read the merchants' charges on a card, oldest first.

        Issuers time a charge to the second and list the newest first, so this is their list reversed: of two charges in
        the same second, the later one stays last.

        Args:
            card_id: The issuer's id for the card.
            since: Unix seconds; only charges made since then. None for all of them.

        Returns:
            The charges.
        """
        params: dict = {"card_token": card_id, "page_size": 100}
        if since is not None:
            params["begin"] = datetime.fromtimestamp(since, UTC)
        listed = list(self.lithic.transactions.list(**params))  # every page, newest first, each to the second
        return [self._named_by(charge_of(t), t) for t in reversed(listed) if _is_purchase(t)]

    def charge(self, charge_id: str) -> Charge:
        """Read one charge again.

        Args:
            charge_id: The issuer's id for the charge.

        Returns:
            The charge.
        """
        t = self.lithic.transactions.retrieve(charge_id)
        return self._named_by(charge_of(t), t)

    def _named_by(self, charge: Charge, t: Any) -> Charge:
        """Return a charge an auth rule declined, with the error code the rule implies.

        Lithic names every conditional rule's decline `AUTH_RULE`, whatever the rule checks. So Provo reads the rules
        that declined the charge (their tokens are in the authorization's `rule_results`). If every one declines by
        where the card pays (merchant, category or country), the charge is `counterparty_rejected`, the outcome
        vocabulary's code for a merchant rule. Otherwise it stays `limit_exceeded`, an amount cap's code. A rule that
        can't be read leaves the charge as it is, with a warning.
        """
        if charge.decline_reason != "AUTH_RULE":
            return charge
        rules = []
        for token in _declining_rules(t):
            try:
                rules.append(self.lithic.auth_rules.v2.retrieve(token))
            except Exception as e:
                log.warning(
                    "couldn't read Lithic auth rule %s, which declined charge %s (%s): told as %s",
                    token,
                    charge.id,
                    e,
                    charge.decline_code,
                )
                return charge
        if rules and all(_on_where(rule) for rule in rules):
            return dataclasses.replace(charge, decline_code=ErrorCode.COUNTERPARTY_REJECTED)
        return charge

    def create(
        self, *, minor: int, currency: str, categories: Sequence[str] | None, key: str, locks: dict | None = None
    ) -> CardView:
        """Issue a new virtual card limited to `minor` in all.

        Args:
            minor: The card's limit in all, in minor units of `currency`.
            currency: The card's currency, in lower case.
            categories: The merchant categories the card may pay, if given.
            key: An idempotency key: the same key gets the same card.
            locks: Further locks: `single_use` (a `SINGLE_USE` card, closed after its first
                charge), `merchant_locked` (a `MERCHANT_LOCKED` card, locked to the first merchant that charges it), and
                `expires`, as `(year, month)`.

        Returns:
            The new card.
        """
        locks = locks or {}
        kind = "SINGLE_USE" if locks.get("single_use") else "VIRTUAL"
        if not locks.get("single_use") and locks.get("merchant_locked"):
            kind = "MERCHANT_LOCKED"
        expires = locks.get("expires")
        card = self.lithic.cards.create(
            type=kind,
            **({"exp_year": f"{expires[0]:04d}", "exp_month": f"{expires[1]:02d}"} if expires else {}),
            spend_limit=minor,
            spend_limit_duration="FOREVER",
            state="OPEN",
            memo=f"provo {key}"[:100],
            **({"account_token": self.account} if self.account else {}),
            extra_headers={"Idempotency-Key": f"provo-card:{header_key(key)}"[:255]},
        )
        return _card(card)

    def limit_to(self, card_id: str, *, minor: int, categories: Sequence[str] | None) -> CardView:
        """Limit a card to at most `minor` per charge (and to `categories`, if given), and make it active.

        Args:
            card_id: The issuer's id for the card.
            minor: The most per charge, in minor units of the card's currency.
            categories: The merchant categories the card may pay, if given.

        Returns:
            The card as it is now.
        """
        updated = self.lithic.cards.update(card_id, spend_limit=minor, spend_limit_duration="TRANSACTION", state="OPEN")
        return _card(updated, self._rules(card_id))

    def reveal(self, card_id: str) -> tuple[str | None, str | None]:
        """Read a card's number and CVC, for the agent's checkout.

        Args:
            card_id: The issuer's id for the card.

        Returns:
            `(number, cvc)`, each None if the issuer didn't give it.
        """
        full = self.lithic.cards.retrieve(card_id)
        return _get(full, "pan"), _get(full, "cvv")

    def close(self, card_id: str) -> None:
        """Cancel a card for good.

        Args:
            card_id: The issuer's id for the card.
        """
        self.lithic.cards.update(card_id, state="CLOSED")

    def refunds(self, settled: dict, receipts: list[dict]) -> list[tuple[str, int]]:
        """Read the merchants' refunds of a settled receipt's charges.

        Lithic records a refund as a transaction of its own (a `RETURN`), not linked to the purchase. So a refund counts
        for this purchase when it is on the same card, from a merchant that charged it for this purchase (its
        descriptor), after that charge, and before the card's next settled purchase at that merchant in `receipts`. A
        merchant's refunds found add up to at most what it captured for this purchase, oldest first.

        Args:
            settled: The settled receipt, as a dict.
            receipts: Your chain, to find the card's later purchases at the same merchants.

        Returns:
            `(reference, minor)` for each refund.
        """
        card = (settled.get("railDetail") or {}).get("cardId")
        ids = _charges(settled)
        mine = [charge_of(self.lithic.transactions.retrieve(i)) for i in ids]
        left: dict[str | None, int] = {}  # by merchant: what it captured, less the refunds found
        since: dict[str | None, int] = {}  # by merchant: its first charge
        for c in mine:
            left[c.merchant_name] = left.get(c.merchant_name, 0) + (c.captured_minor or 0)
            since[c.merchant_name] = min(since.get(c.merchant_name, c.created), c.created)
        begin = datetime.fromtimestamp(min(since.values()), UTC)
        listed = list(self.lithic.transactions.list(card_token=card, begin=begin, page_size=100))  # every page
        others = {
            i
            for r in receipts
            if (r.get("outcome") or {}).get("status") == "settled" and (r.get("railDetail") or {}).get("cardId") == card
            for i in _charges(r)
        } - set(ids)
        until: dict[str | None, int] = {}  # by merchant: the next purchase's first charge there
        for t in listed:  # the later purchases are in this one list: none fetched apart
            at, name = _epoch(_get(t, "created")), _descriptor(t)
            if _get(t, "token") in others and name in since and at > since[name]:
                until[name] = min(until.get(name, at), at)
        found = []
        for t in sorted(reversed(listed), key=lambda t: _epoch(_get(t, "created"))):  # oldest first, a tie as made
            at, name = _epoch(_get(t, "created")), _descriptor(t)
            if _is_purchase(t) or name not in since or at < since[name] or at >= until.get(name, at + 1):
                continue
            if _get(t, "status") != "SETTLED":
                continue
            minor = min(abs(int(_get(t, "settled_amount") or _get(t, "amount") or 0)), left[name])
            if minor:
                found.append((_get(t, "token"), minor))
                left[name] -= minor
        return found

    def disputes(self, settled: dict) -> list[tuple[str, str, int | None]]:
        """Read the disputes (chargebacks) on a settled receipt's charges.

        Args:
            settled: The settled receipt, as a dict.

        Returns:
            `(reference, state, minor)` for each dispute. The state is `"open"`, `"won"` or `"lost"` (lost, withdrawn or
            expired).
        """
        # with no page_size, and of at most 50 charges at once: Lithic refuses more (400)
        ids = _charges(settled)
        asked = (ids[n : n + 50] for n in range(0, len(ids), 50))
        listed = [x for some in asked for x in self.lithic.disputes.list(transaction_tokens=some)]
        return [(_get(x, "token"), DISPUTE_STATES.get(_get(x, "status"), "open"), _get(x, "amount")) for x in listed]


# Lithic's dispute statuses: CASE_WON, the money comes back; CASE_CLOSED, lost or withdrawn; the rest, open.
DISPUTE_STATES = {"CASE_WON": "won", "CASE_CLOSED": "lost"}


def _charges(settled: dict) -> list[str]:
    """Return the ids of a settled receipt's charges: every one it names, or the one it settled by."""
    return charge_ids(settled.get("railDetail") or {})[0] or [settled["railReference"]]


def _descriptor(t: Any) -> str | None:
    return _get(_get(t, "merchant"), "descriptor")


def _epoch(value: Any) -> int:
    if isinstance(value, datetime):
        return int(value.timestamp())
    if isinstance(value, str):
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
    return int(value or 0)


def _is_purchase(t: Any) -> bool:
    """A merchant's charge (a debit), not a refund: a RETURN is a credit of its own."""
    events = _get(t, "events") or []
    if events:
        return any(_get(e, "effective_polarity") == "DEBIT" for e in events)
    return int(_get(t, "amount") or 0) >= 0


def _card(card: Any, rules: Sequence[Any] = ()) -> CardView:
    """Return a Lithic card as a `CardView`, with what it's locked to.

    Its type can lock it (`MERCHANT_LOCKED` or `SINGLE_USE`), and so can the auth rules in force on it.
    """
    state, kind = _get(card, "state"), _get(card, "type")
    limit = int(_get(card, "spend_limit") or 0)
    return CardView(
        id=_get(card, "token"),
        last4=_get(card, "last_four"),
        exp_month=int(_get(card, "exp_month")) if _get(card, "exp_month") else None,
        exp_year=int(_get(card, "exp_year")) if _get(card, "exp_year") else None,
        active=state == "OPEN",
        state=str(state),
        currency=str(_get(card, "cardholder_currency") or "USD").lower(),
        limit_minor=limit or None,  # 0: no limit of its own
        holder=_get(card, "account_token"),
        merchant_locked=LOCKING_TYPES.get(kind) == "merchant_locked" or any(_merchant_lock(r) for r in rules),
        single_use=LOCKING_TYPES.get(kind) == "single_use",
        narrowed=any(_narrowing(r) for r in rules),
    )


def _in_force(rule: Any) -> Any:
    """Return an auth rule's parameters in force now, or None.

    None for an inactive rule, or one that is only a draft: a draft declines nothing until it's promoted.
    """
    if _get(rule, "state") != "ACTIVE":
        return None
    return _get(_get(rule, "current_version"), "parameters")


def _merchant_lock(rule: Any) -> bool:
    """Whether a rule in force keeps the card to the merchants it names.

    That is a conditional rule declining every other merchant by its ID or descriptor, or a `MERCHANT_LOCK`.
    """
    if _get(rule, "type") == "MERCHANT_LOCK":
        return bool(_get(_in_force(rule), "merchants"))
    conditions = _declining_conditions(rule)
    if len(conditions) != 1:
        return False
    (condition,) = conditions
    pair = (_get(condition, "attribute"), _get(condition, "operation"))
    return pair in LOCKING_CONDITIONS and bool(_get(condition, "value"))


def _narrowing(rule: Any) -> bool:
    """A conditional rule in force that declines authorizations by where the card pays (NARROWING_ATTRIBUTES)."""
    return any(_get(c, "attribute") in NARROWING_ATTRIBUTES for c in _declining_conditions(rule))


def _declining_conditions(rule: Any) -> list:
    """Return the conditions of a conditional rule in force that declines authorizations; none otherwise."""
    if _get(rule, "type") != "CONDITIONAL_ACTION" or _get(rule, "event_stream") != "AUTHORIZATION":
        return []
    params = _in_force(rule)
    return list(_get(params, "conditions") or []) if _get(params, "action") == "DECLINE" else []


def _declining_rules(t: Any) -> list[str]:
    """Return the tokens of the auth rules that declined a transaction, from its newest event naming any."""
    for event in reversed(_get(t, "events") or []):
        tokens = [_get(r, "auth_rule_token") for r in _get(event, "rule_results") or []]
        if any(tokens):
            return [token for token in tokens if token]
    return []


def _on_where(rule: Any) -> bool:
    """Whether a rule declines only by where the card pays (merchant, category or country).

    Read from the rule's current version, which declined, whatever its state since.
    """
    if _get(rule, "type") == "MERCHANT_LOCK":
        return True
    conditions = _get(_get(_get(rule, "current_version"), "parameters"), "conditions") or []
    return bool(conditions) and all(_get(c, "attribute") in NARROWING_ATTRIBUTES for c in conditions)


def charge_of(t: Any) -> Charge:
    """Return a Lithic transaction as the card rail's `Charge`.

    `PENDING` is authorized. `SETTLED` is cleared at its `settled_amount`, which may be less than authorized. `VOIDED`
    and `EXPIRED` were released without clearing.

    Args:
        t: The transaction, as Lithic's API returns it.
    """
    status = _get(t, "status")
    result = _get(t, "result")
    approved = status != "DECLINED" and result == "APPROVED"
    events = _get(t, "events") or []
    clearings = [e for e in events if _get(e, "type") == "CLEARING"]
    merchant = _get(t, "merchant") or {}
    settlement = _get(_get(t, "amounts"), "settlement")
    reason, code = (None, None) if approved else _decline(t)
    return Charge(
        id=_get(t, "token"),
        created=_epoch(_get(t, "created")),
        approved=approved,
        state="pending" if status == "PENDING" else "released" if status in ("VOIDED", "EXPIRED") else "closed",
        issuer_status=status,
        decline_reason=reason,
        decline_code=code,
        captured_minor=abs(int(_get(t, "settled_amount") or 0)) if approved and status == "SETTLED" else None,
        capture_ids=[str(_get(e, "token")) for e in clearings],
        currency=str(_get(settlement, "currency") or _get(t, "merchant_currency") or "") or None,
        merchant_name=_get(merchant, "descriptor"),
        merchant_category=_get(merchant, "mcc"),
        merchant_network_id=_get(merchant, "acceptor_id"),
    )
