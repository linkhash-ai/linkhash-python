"""An in-memory Lithic, shaped like lithic-python's client and models: cards, their transactions, their auth
rules, and the sandbox's simulations (a merchant authorizing, clearing, voiding, refunding). Like the sandbox, a new
transaction is listed only after `lag` seconds, and an authorization is decided by the card's rules in force as the
sandbox decides them: a conditional rule whose conditions all match declines it, naming itself in the
event's rule_results, and a MERCHANT_LOCK rule declines nothing."""

import itertools
import time
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace as NS


class NotFoundError(Exception):
    pass


class Page:
    """One page of a list, as lithic-python hands it: `data` is this page's alone, and iterating reads the rest too."""

    def __init__(self, data, after=None):
        self.data, self.has_more, self._after = data, after is not None, after

    def __iter__(self):
        yield from self.data
        if self._after is not None:
            yield from self._after(self.data[-1].token)


class FakeLithic:
    def __init__(self, lag: float = 0.0):
        self.declines: tuple[str, list[str]] | None = None  # (result, detailed_results) it declines the next with
        self.currency = "USD"  # what its transactions are settled in
        self.names_no_currency = False  # its transactions name no currency (neither settlement nor merchant)
        self.fails_to_list: Exception | None = None  # an error Lithic answers listing transactions with
        self.fails_to_issue: Exception | None = None  # an error Lithic answers creating a card with (one of the SDK's)
        self.at: datetime | None = None  # the second it stamps transactions with (whole, as Lithic's); None: now's
        self.lag, self.cards_, self.txs, self.by_key, self.writes = lag, {}, {}, {}, 0
        self._n = itertools.count(1)
        self.cards, self.transactions = _Cards(self), _Transactions(self)
        self.disputes, self.disputes_ = _Disputes(self), []
        self.rules, self.fails_to_list_rules = [], None  # auth rules (each bound to cards), and an error listing them
        self.fails_to_read_rule: Exception | None = None  # an error Lithic answers reading one rule with
        self.auth_rules = NS(v2=_AuthRules(self))

    def own_card(
        self, limit_minor=2000, duration="TRANSACTION", state="OPEN", token=None, kind="VIRTUAL", expires=None
    ) -> NS:
        """A card the agent issued itself (not through Provo): kind is Lithic's card type (VIRTUAL, SINGLE_USE,
        MERCHANT_LOCKED, ...), expires its (year, month)."""
        return self._new_card(limit_minor, duration, state, token=token, kind=kind, expires=expires)

    def rule(self, card, kind="MERCHANT_LOCK", *, promoted=True, state="ACTIVE", parameters=None) -> NS:
        """An auth rule on the card, as Lithic makes one: a draft (shadowing) until it's promoted. A MERCHANT_LOCK
        names Example Air; a CONDITIONAL_ACTION declines every merchant category but airlines'."""
        if parameters is None:
            parameters = (
                {"merchants": [{"descriptor": "Example Air", "merchant_id": None, "comment": None}], "locked_at": None}
                if kind == "MERCHANT_LOCK"
                else {
                    "action": "DECLINE",
                    "conditions": [{"attribute": "MCC", "operation": "IS_NOT_ONE_OF", "value": ["3000"]}],
                }
            )
        version = NS(version=1, parameters=parameters)
        rule = NS(
            token=str(uuid.uuid4()),
            type=kind,
            state=state,
            event_stream="AUTHORIZATION",
            name=None,
            card_tokens=[card.token],
            account_tokens=[],
            business_account_tokens=[],
            entities={"include": [{"type": "CARD", "token": card.token}], "exclude": []},
            program_level=False,
            lithic_managed=False,
            current_version=version if promoted else None,
            draft_version=None if promoted else NS(version=1, parameters=parameters, state="SHADOWING", error=None),
        )
        self.rules.append(rule)
        return rule

    def _new_card(self, limit, duration, state, memo=None, token=None, kind="VIRTUAL", expires=None) -> NS:
        n = next(self._n)
        year, month = expires or (2031, 11)
        card = NS(
            token=token or str(uuid.uuid4()),
            account_token="acct-" + "0" * 4,
            type=kind,
            state=state,
            spend_limit=limit,
            spend_limit_duration=duration,
            last_four=f"{n:04d}",
            exp_month=f"{month:02d}",
            exp_year=str(year),
            cardholder_currency="USD",
            memo=memo,
            pan=f"411111111111{n:04d}",
            cvv="321",
        )
        self.cards_[card.token] = card
        return card

    def _tx(self, card, amount, descriptor, mcc, status, result, events, acceptor="ACQ-1") -> NS:
        t = NS(
            token=str(uuid.uuid4()),
            card_token=card.token,
            created=(self.at or datetime.now(UTC)).replace(microsecond=0),  # to the second, as Lithic sends it
            made=next(self._n),  # the order they were made in, which Lithic lists newest first within a second too
            visible_at=time.monotonic() + self.lag,
            amount=amount,
            settled_amount=0,
            status=status,
            result=result,
            merchant=NS(descriptor=descriptor, mcc=mcc, acceptor_id=acceptor),
            merchant_currency=None if self.names_no_currency else self.currency,
            amounts=NS(settlement=NS(currency=None if self.names_no_currency else self.currency)),
            events=events,
        )
        self.txs[t.token] = t
        return t

    def _visible(self, t) -> bool:
        return time.monotonic() >= t.visible_at

    def _declined_by(self, card, seen) -> tuple[str, list[NS]] | None:
        """(the reason, the rule results) when a conditional rule in force on the card declines an authorization
        with these attributes (seen), as Lithic's sandbox names it: a rule on the merchant category as
        PROGRAM_USAGE_RESTRICTION, any other as AUTH_RULE. A MERCHANT_LOCK rule declines nothing there."""
        for rule in self.rules:
            params = rule.current_version.parameters if rule.current_version is not None else None
            if card.token not in rule.card_tokens or rule.state != "ACTIVE" or params is None:
                continue
            if rule.type != "CONDITIONAL_ACTION" or params.get("action") != "DECLINE":
                continue
            conditions = params["conditions"]
            if all(_matches(c, seen) for c in conditions):
                kind = "PROGRAM_USAGE_RESTRICTION" if any(c["attribute"] == "MCC" for c in conditions) else "AUTH_RULE"
                said = ", ".join(f"{c['attribute']}={seen[c['attribute']]}" for c in conditions)
                why = NS(
                    auth_rule_token=rule.token,
                    result=kind,
                    name=rule.name,
                    explanation=f"All conditions satisfied: {said}",
                )
                return kind, [why]
        return None


def _matches(condition, seen) -> bool:
    """Whether an authorization with these attributes matches a rule's condition, for the operations stood in."""
    value, operation = seen[condition["attribute"]], condition["operation"]
    if operation == "IS_ONE_OF":
        return value in condition["value"]
    if operation == "IS_NOT_ONE_OF":
        return value not in condition["value"]
    if operation == "IS_GREATER_THAN":
        return value > condition["value"]
    raise NotImplementedError(f"the stand-in has no {operation}")


def _event(kind, amount, result="APPROVED", polarity="DEBIT", detailed=(), rule_results=()):
    return NS(
        token=str(uuid.uuid4()),
        type=kind,
        amount=amount,
        result=result,
        effective_polarity=polarity,
        detailed_results=list(detailed),
        rule_results=list(rule_results),
    )


class _Disputes:
    def __init__(self, fake):
        self.f = fake

    def list(self, *, transaction_tokens=(), page_size=None):
        if transaction_tokens and page_size is not None:  # as Lithic answers (400)
            raise ValueError("page_size cannot be specified when transaction_tokens is specified")
        if len(transaction_tokens) > 50:  # likewise
            raise ValueError("transaction_tokens cannot be longer than 50")
        return Page([d for d in self.f.disputes_ if d.transaction_token in transaction_tokens])

    def add(self, transaction_token, status, amount):
        """A dispute on a transaction, as Lithic lists it (NEW, SUBMITTED, CASE_WON, CASE_CLOSED, ...)."""
        d = NS(token=f"dsp-{next(self.f._n)}", transaction_token=transaction_token, status=status, amount=amount)
        self.f.disputes_.append(d)
        return d


class _AuthRules:
    def __init__(self, fake):
        self.f = fake

    def list(self, *, card_token=None, **params):
        """The auth rules bound to the card, as Lithic lists them (one page)."""
        if self.f.fails_to_list_rules is not None:
            raise self.f.fails_to_list_rules
        return Page([r for r in self.f.rules if card_token is None or card_token in r.card_tokens])

    def retrieve(self, auth_rule_token):
        if self.f.fails_to_read_rule is not None:
            raise self.f.fails_to_read_rule
        found = next((r for r in self.f.rules if r.token == auth_rule_token), None)
        if found is None:
            raise NotFoundError(auth_rule_token)
        return found

    def create(self, *, type, parameters, entities=None, card_tokens=(), **params):
        """A new rule on the cards it names (entities.include, or card_tokens), as Lithic makes it: a draft, which
        shadows and declines nothing, until it's promoted."""
        included = (entities or {}).get("include", [])
        named = [e["token"] for e in included if e.get("type") == "CARD"] or list(card_tokens)
        rule = self.f.rule(self.f.cards.retrieve(named[0]), type, promoted=False, parameters=parameters)
        rule.card_tokens = named
        rule.entities = {"include": [{"type": "CARD", "token": t} for t in named], "exclude": []}
        return rule

    def promote(self, auth_rule_token):
        """The rule's draft becomes its current version: the rule is in force."""
        rule = next(r for r in self.f.rules if r.token == auth_rule_token)
        rule.current_version, rule.draft_version = NS(version=1, parameters=rule.draft_version.parameters), None
        return rule


class _Cards:
    def __init__(self, fake):
        self.f = fake

    def retrieve(self, card_token):
        if card_token not in self.f.cards_:
            raise NotFoundError(card_token)
        return self.f.cards_[card_token]

    def create(self, *, type, spend_limit, spend_limit_duration, state, memo=None, account_token=None, **options):
        extra_headers = options.get("extra_headers")
        self.f.writes += 1
        if self.f.fails_to_issue is not None:
            raise self.f.fails_to_issue
        key = (extra_headers or {}).get("Idempotency-Key")  # without one, every create is a new card
        if key is not None and key in self.f.by_key:
            return self.f.cards_[self.f.by_key[key]]
        card = self.f._new_card(spend_limit, spend_limit_duration, state, memo)
        card.account_token = account_token or card.account_token
        if key is not None:
            self.f.by_key[key] = card.token
        return card

    def update(self, card_token, **changes):
        self.f.writes += 1
        card = self.retrieve(card_token)
        for k, v in changes.items():
            setattr(card, k, v)
        return card


class _Transactions:
    def __init__(self, fake):
        self.f = fake

    def list(self, *, card_token, begin=None, page_size=50, starting_after=None):
        if self.f.fails_to_list is not None:
            raise self.f.fails_to_list
        found = [
            t
            for t in self.f.txs.values()
            if t.card_token == card_token and self.f._visible(t) and (begin is None or t.created >= begin)
        ]
        newest = sorted(found, key=lambda t: (t.created, t.made), reverse=True)  # Lithic's order: newest first
        if starting_after is not None:
            newest = newest[[t.token for t in newest].index(starting_after) + 1 :]
        size = min(page_size, 100)  # Lithic's largest page

        def after(token):
            return self.list(card_token=card_token, begin=begin, page_size=page_size, starting_after=token)

        return Page(newest[:size], after if len(newest) > size else None)

    def retrieve(self, token):
        t = self.f.txs.get(token)
        if t is None or not self.f._visible(t):
            raise NotFoundError(token)
        return t

    # the sandbox's simulations: what a merchant does with the card

    def simulate_authorization(
        self, *, amount, descriptor, pan, mcc="5999", merchant_acceptor_id="ACQ-1", merchant_acceptor_country="USA"
    ):
        card = next(c for c in self.f.cards_.values() if c.pan == pan)
        result, detailed, ruled = "APPROVED", (), ()
        seen = {"MCC": mcc, "MERCHANT_ID": merchant_acceptor_id, "DESCRIPTOR": descriptor, "TRANSACTION_AMOUNT": amount}
        seen["COUNTRY"] = merchant_acceptor_country
        if card.state != "OPEN":
            result = "CARD_CLOSED" if card.state == "CLOSED" else "CARD_PAUSED"
        elif card.spend_limit and amount > card.spend_limit:
            result = "USER_TRANSACTION_LIMIT"
        elif (declined := self.f._declined_by(card, seen)) is not None:
            (reason, ruled), result = declined, "DECLINED"
            detailed = (reason,)
        if self.f.declines is not None:  # the switch: Lithic declines it, with its result and detailed results
            result, detailed = self.f.declines
        status = "PENDING" if result == "APPROVED" else "DECLINED"
        ev = [_event("AUTHORIZATION", amount, result, detailed=detailed, rule_results=ruled)]
        return self.f._tx(card, amount, descriptor, mcc, status, result, ev, merchant_acceptor_id)

    def simulate_clearing(self, *, token, amount=None):
        t = self.f.txs[token]
        cleared = t.amount if amount is None else amount
        t.events.append(_event("CLEARING", cleared))
        t.status, t.settled_amount = "SETTLED", cleared
        return NS(debugging_request_id="x")

    def simulate_void(self, *, token, type="AUTHORIZATION_REVERSAL"):
        t = self.f.txs[token]
        t.events.append(_event(type, -t.amount))
        t.status = "VOIDED"
        return NS(debugging_request_id="x")

    def simulate_return(self, *, amount, descriptor, pan):
        card = next(c for c in self.f.cards_.values() if c.pan == pan)
        refund = [_event("RETURN", -amount, polarity="CREDIT")]
        t = self.f._tx(card, -amount, descriptor, "9522", "SETTLED", "APPROVED", refund)
        t.settled_amount = -amount
        return t
