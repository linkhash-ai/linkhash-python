"""The Lithic card adapter, offline: an in-memory Lithic (tests/support/lithic_sandbox.py) shaped like
lithic-python's client, where the merchant authorizes, clears, voids and refunds as the sandbox's
simulations do. Each ending becomes the right receipt, in one chain that CardChecks verifies."""

import json
import logging
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import cast

import pytest

pytest.importorskip("lithic", reason="install with: uv run --group rails ...")

from lithic import Lithic
from support.clock import into_the_next_second
from support.issuer_servers import lithic_server
from support.lithic_sandbox import FakeLithic
from support.values import present

from linkhash.provo import NO_POLICY, LocalSigner, Money, payment, verify
from linkhash.provo.rails.card import CardChecks
from linkhash.provo.rails.card.lithic import attach, money_back, resolve

KEY = LocalSigner(bytes(range(32)))


def sdk(fake: FakeLithic) -> Lithic:
    """The in-memory Lithic, where a test made its own: as the client attach() takes."""
    return cast("Lithic", fake)


@contextmanager
def over_http(fake: FakeLithic, key: str = "offline"):
    """Lithic's own SDK, with the in-memory Lithic behind its REST API: its lists come in pages."""
    with lithic_server(fake) as server, Lithic(api_key=key, base_url=server.url) as client:
        yield client


@pytest.fixture
def lithic():
    return FakeLithic()


def buy(cards, card, merchant_does, *, key="k1", prev=None, keep_open=False):
    """One purchase: the agent names the card, then the merchant does what merchant_does says."""
    with payment(agent_name="trip-agent", idempotency_key=key, prev_hash=prev) as p:
        most = cards.paying_with(card.token, merchant="Example Air", keep_open=keep_open)
        merchant_does(card)
    assert p.receipt is not None
    return p.receipt.to_dict(), most


def charge(lithic, amount, clear=None, merchant="Example Air"):
    def go(card):
        t = lithic.transactions.simulate_authorization(amount=amount, descriptor=merchant, pan=card.pan, mcc="3000")
        if clear is not None:
            lithic.transactions.simulate_clearing(token=t.token, amount=clear)

    return go


def test_a_cleared_purchase_is_settled_at_what_cleared(lithic):
    card = lithic.own_card(limit_minor=2000)
    r, most = buy(attach(KEY, lithic, policy=NO_POLICY), card, charge(lithic, 1000, clear=800))
    assert most == {"amount": "20", "currency": "USD"} == r["intent"]["maxMoney"]
    assert r["outcome"]["status"] == "settled" and r["outcome"]["finalityClass"] == "reversible_window"
    assert r["amountSettled"] == {"amount": "8", "currency": "USD"}
    x = r["railDetail"]
    assert x["issuer"] == "lithic" and x["cardId"] == card.token and x["last4"] == card.last_four
    assert r["railReference"] == x["authorizationId"] and x["merchantName"] == "Example Air"
    assert x["cardholder"] == card.account_token and x["merchantCategory"] == "3000"
    text = json.dumps(r)
    assert card.pan not in text and '"321"' not in text  # number and CVV never recorded
    assert lithic.writes == 0  # paying_with only reads


@pytest.mark.parametrize(
    "merchant, status, code",
    [
        ("over-limit", "failed", "limit_exceeded"),
        ("nothing", "cancelled", None),
        ("authorized", "pending", None),
    ],
)
def test_each_ending(lithic, merchant, status, code, slept):
    card = lithic.own_card(limit_minor=2000)
    does = {
        "over-limit": charge(lithic, 5000),
        "nothing": lambda c: None,
        "authorized": charge(lithic, 500),
    }[merchant]
    r, _ = buy(attach(KEY, lithic, policy=NO_POLICY), card, does)
    assert r["outcome"]["status"] == status
    if code:
        assert r["outcome"]["error"]["code"] == code and r["railDetail"]["declineReason"] == "USER_TRANSACTION_LIMIT"


@pytest.mark.parametrize(
    "result, detailed, reason, code",
    [
        ("USER_TRANSACTION_LIMIT", ["CARD_SPEND_LIMIT_EXCEEDED"], "USER_TRANSACTION_LIMIT", "limit_exceeded"),
        # DECLINED is Lithic's catch-all: the reason is in the authorization's detailed_results
        ("DECLINED", ["CARD_SPEND_LIMIT_EXCEEDED"], "CARD_SPEND_LIMIT_EXCEEDED", "limit_exceeded"),
        # a merchant, category or country rule is POV's counterparty_rejected (a merchant rule): limit_exceeded is
        # for amount and velocity caps, which waiting resets, and waiting never lets a blocked category through
        ("DECLINED", ["AUTH_RULE_BLOCKED_MCC"], "AUTH_RULE_BLOCKED_MCC", "counterparty_rejected"),
        ("DECLINED", ["AUTH_RULE_BLOCKED_COUNTRY"], "AUTH_RULE_BLOCKED_COUNTRY", "counterparty_rejected"),
        (
            "DECLINED",
            ["MERCHANT_LOCKED_CARD_ATTEMPTED_ELSEWHERE"],
            "MERCHANT_LOCKED_CARD_ATTEMPTED_ELSEWHERE",
            "counterparty_rejected",
        ),
        ("UNAUTHORIZED_MERCHANT", [], "UNAUTHORIZED_MERCHANT", "counterparty_rejected"),
        ("DECLINED", ["LITHIC_SYSTEM_ERROR"], "LITHIC_SYSTEM_ERROR", "rail_unavailable"),
        # the program's own restriction, as Lithic's sandbox sends it: a merchant category it restricts,
        # as the catch-all DECLINED, and a merchant it blocks, as MERCHANT_BLACKLIST
        ("DECLINED", ["PROGRAM_USAGE_RESTRICTION"], "PROGRAM_USAGE_RESTRICTION", "counterparty_rejected"),
        ("MERCHANT_BLACKLIST", ["PROGRAM_USAGE_RESTRICTION"], "MERCHANT_BLACKLIST", "counterparty_rejected"),
        # a detailed result Provo leaves to the default: still the reason the receipt names, not the catch-all
        ("DECLINED", ["SECURITY_VIOLATION"], "SECURITY_VIOLATION", "counterparty_rejected"),
        ("DECLINED", ["DECLINED"], "DECLINED", "counterparty_rejected"),  # nothing more specific
        ("DECLINED", [], "DECLINED", "counterparty_rejected"),
        ("IGNORED_TTL_EXPIRY", [], "IGNORED_TTL_EXPIRY", "timeout"),  # Lithic couldn't answer in time
    ],
)
def test_a_decline_reads_lithic_s_detailed_results_when_its_result_is_the_catch_all(
    lithic, result, detailed, reason, code
):
    lithic.declines = (result, detailed)
    card = lithic.own_card(limit_minor=2000)
    r, _ = buy(attach(KEY, lithic, policy=NO_POLICY), card, charge(lithic, 500))
    assert r["outcome"]["status"] == "failed"
    assert (r["railDetail"]["declineReason"], r["outcome"]["error"]["code"]) == (reason, code)


def declining(*conditions):
    """A conditional auth rule's parameters: decline an authorization that matches every condition."""
    return {
        "action": "DECLINE",
        "conditions": [dict(zip(("attribute", "operation", "value"), c, strict=True)) for c in conditions],
    }


@pytest.mark.parametrize(
    "conditions, code",
    [
        # Lithic's sandbox names every conditional rule's decline AUTH_RULE, so the rule that declined
        # says which it was: one on where the card pays, here the merchant, is POV's merchant rule...
        ([("MERCHANT_ID", "IS_NOT_ONE_OF", ["HOTEL-4417"])], "counterparty_rejected"),
        ([("DESCRIPTOR", "IS_NOT_ONE_OF", ["Example Hotel"])], "counterparty_rejected"),
        ([("COUNTRY", "IS_ONE_OF", ["USA"]), ("DESCRIPTOR", "IS_ONE_OF", ["Example Air"])], "counterparty_rejected"),
        # ...and one on how much is an amount cap, as is a rule on both
        ([("TRANSACTION_AMOUNT", "IS_GREATER_THAN", 300)], "limit_exceeded"),
        (
            [("DESCRIPTOR", "IS_ONE_OF", ["Example Air"]), ("TRANSACTION_AMOUNT", "IS_GREATER_THAN", 300)],
            "limit_exceeded",
        ),
    ],
)
def test_an_auth_rule_s_decline_is_told_by_the_rule_that_declined(lithic, conditions, code):
    """Catches a merchant rule's decline told as an amount cap (limit_exceeded, which waiting resets, and no wait
    lets another merchant through), or an amount cap's told as a merchant rule."""
    card = lithic.own_card(limit_minor=2000)
    lithic.rule(card, "CONDITIONAL_ACTION", parameters=declining(*conditions))
    r, _ = buy(attach(KEY, lithic, policy=NO_POLICY), card, charge(lithic, 500))  # 5.00 at Example Air, in the USA
    assert r["outcome"]["status"] == "failed"
    assert (r["railDetail"]["declineReason"], r["outcome"]["error"]["code"]) == ("AUTH_RULE", code)


def test_a_declining_rule_that_can_t_be_read_leaves_its_decline_an_amount_cap_with_a_warning(lithic, caplog):
    """Telling a decline apart reads the rule, which a key may not be allowed to: the receipt stays as Lithic named it
    (limit_exceeded) and the log says why. Catches a failed read that loses the receipt, or one kept quiet."""
    card = lithic.own_card(limit_minor=2000)
    lithic.rule(card, "CONDITIONAL_ACTION", parameters=declining(("MERCHANT_ID", "IS_NOT_ONE_OF", ["HOTEL-4417"])))
    lithic.fails_to_read_rule = RuntimeError("Lithic is down")
    with caplog.at_level(logging.WARNING, logger="linkhash.provo"):
        r, _ = buy(attach(KEY, lithic, policy=NO_POLICY), card, charge(lithic, 500))
    assert (r["railDetail"]["declineReason"], r["outcome"]["error"]["code"]) == ("AUTH_RULE", "limit_exceeded")
    said = [m.getMessage() for m in caplog.records if "couldn't read Lithic auth rule" in m.getMessage()]
    assert said and "Lithic is down" in said[0] and r["railDetail"]["authorizationId"] in said[0]


def test_a_charge_listed_late_is_still_counted():
    """The sandbox lists a new transaction about a second later: the receipt waits for it."""
    lithic = FakeLithic(lag=1.0)
    card = lithic.own_card()
    started = time.monotonic()
    r, _ = buy(attach(KEY, sdk(lithic), policy=NO_POLICY), card, charge(lithic, 500, clear=500))
    assert r["outcome"]["status"] == "settled" and time.monotonic() - started >= 1.0


def test_a_purchase_with_no_charge_asks_again_every_half_second_for_lithic_s_listing_lag(lithic, slept):
    """Lithic may take a moment to list a new charge, so a purchase with none yet asks again, every half second, for
    3 seconds, before it counts as uncharged. Catches the wait timed on the clock (which the time each ask takes
    shortens, and a test can't skip) or dropped, so a charge listed late is missed."""
    r, _ = buy(attach(KEY, lithic, policy=NO_POLICY), lithic.own_card(), lambda c: None)
    assert r["outcome"]["status"] == "cancelled"
    assert slept == [0.5] * 6


def test_resolve_reads_a_pending_charge_again(lithic):
    card = lithic.own_card()
    first, _ = buy(attach(KEY, lithic, policy=NO_POLICY), card, charge(lithic, 500))
    assert first["outcome"]["status"] == "pending"
    assert resolve(first, prev_hash=first["receiptHash"], signer=KEY, lithic_client=lithic) is None  # not yet
    lithic.transactions.simulate_clearing(token=first["railDetail"]["authorizationId"])
    done = present(resolve(first, prev_hash=first["receiptHash"], signer=KEY, lithic_client=lithic)).to_dict()
    assert done["outcome"]["status"] == "settled" and done["railDetail"]["resolvesReceiptId"] == first["receiptId"]
    second, _ = buy(
        attach(KEY, lithic, policy=NO_POLICY), card, charge(lithic, 300), key="k2", prev=done["receiptHash"]
    )
    lithic.transactions.simulate_void(token=second["railDetail"]["authorizationId"])
    voided = present(resolve(second, prev_hash=second["receiptHash"], signer=KEY, lithic_client=lithic)).to_dict()
    assert voided["outcome"]["status"] == "failed" and voided["outcome"]["stage"] == "settle"
    chain = [first, done, second, voided]
    assert verify(chain, [KEY.public_key()], checks=[CardChecks()]).ok


def test_refunds_are_matched_to_their_purchase(lithic):
    """Lithic doesn't link a refund to its purchase: it counts for the purchase on the same card at the
    same merchant, made before it and after no later purchase there, up to what the purchase settled.
    Read-only: no receipt is written."""
    card = lithic.own_card()
    cards = attach(KEY, lithic, policy=NO_POLICY)
    a, _ = buy(cards, card, charge(lithic, 1000, clear=1000))
    into_the_next_second()  # Lithic's times are to the second
    lithic.transactions.simulate_return(amount=300, descriptor="Example Air", pan=card.pan)
    lithic.transactions.simulate_return(amount=50, descriptor="Hotel X", pan=card.pan)  # another merchant's
    into_the_next_second()
    b, _ = buy(cards, card, charge(lithic, 400, clear=400), key="k2", prev=a["receiptHash"])
    into_the_next_second()
    lithic.transactions.simulate_return(amount=400, descriptor="Example Air", pan=card.pan)  # b's
    chain = [a, b]
    got = money_back(a, receipts=chain, lithic_client=lithic)
    assert [(m.kind, present(m.amount)["amount"]) for m in got] == [("refund", "3")]
    assert [(m.kind, present(m.amount)["amount"]) for m in money_back(b, receipts=chain, lithic_client=lithic)] == [
        ("refund", "4")
    ]
    assert verify(chain, [KEY.public_key()], checks=[CardChecks()]).ok


def test_issuing_is_an_option_and_idempotent(lithic):
    with (
        payment(agent_name="a", idempotency_key="k", prev_hash=None),
        pytest.raises(ValueError, match="needs a holder"),
    ):
        attach(KEY, lithic, policy=NO_POLICY).issue(Money("12.00", "USD"))
    cards = attach(KEY, lithic, policy=NO_POLICY, issuing=True)
    bad: dict  # what each case gets wrong, as issue()'s keywords
    for bad, why in (({"categories": ["airlines"]}, "auth rule"), ({}, "USD")):
        with payment(agent_name="a", idempotency_key="k", prev_hash=None), pytest.raises(ValueError, match=why):
            cards.issue(Money("12.00", "EUR" if why == "USD" else "USD"), **bad)
    tokens, paid = [], []
    for _ in range(2):  # a retry with the same key gets the same card
        with payment(agent_name="a", idempotency_key="k-issue", prev_hash=None) as p:
            issued = cards.issue(Money("12.00", "USD"), merchant="Example Air")
            assert issued.number and issued.cvc
            lithic.transactions.simulate_authorization(amount=1200, descriptor="Example Air", pan=issued.number)
        tokens.append(issued.id)
        paid.append(p)
    assert tokens[0] == tokens[1] and len(lithic.cards_) == 1
    r = present(paid[-1].receipt).to_dict()
    assert r["outcome"]["status"] == "pending" and r["intent"]["maxMoney"] == {"amount": "12.00", "currency": "USD"}
    assert lithic.cards_[tokens[0]].spend_limit_duration == "FOREVER"
    assert r["railDetail"]["cardholder"] == lithic.cards_[tokens[0]].account_token
    assert cards.cancel(tokens[0]) and lithic.cards_[tokens[0]].state == "CLOSED"


def test_use_limits_a_card_to_one_purchase_and_counts_only_its_charges(lithic):
    card = lithic.own_card(limit_minor=0)  # no limit of its own
    lithic.transactions.simulate_authorization(amount=100, descriptor="Old", pan=card.pan)  # before the block
    cards = attach(KEY, lithic, policy=NO_POLICY, issuing=True)
    with payment(agent_name="a", idempotency_key="k", prev_hash=None) as p:
        cards.use(card.token, Money("7.00", "USD"), merchant="Example Air")
        lithic.transactions.simulate_authorization(amount=900, descriptor="Example Air", pan=card.pan)
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert card.spend_limit == 700 and card.spend_limit_duration == "TRANSACTION"
    assert r["outcome"]["status"] == "failed" and r["railDetail"]["authorizations"] == 1  # only this block's


def test_card_ids_and_checks(lithic):
    with (
        pytest.raises(ValueError, match="Lithic card token"),
        payment(agent_name="a", idempotency_key="k", prev_hash=None),
    ):
        attach(KEY, lithic, policy=NO_POLICY).paying_with("ic_123")
    card = lithic.own_card()
    r, _ = buy(attach(KEY, lithic, policy=NO_POLICY), card, charge(lithic, 500, clear=500))
    assert CardChecks().check_receipt(r, r["railDetail"]) is None
    assert "lithic card id" in present(CardChecks().check_receipt(r, {**r["railDetail"], "cardId": "ic_1"}))


def test_amounts_are_exact_whatever_precision_the_host_set(lithic):
    """A charge's minor units become its amount exactly, even with the host's decimal precision set below its digits."""
    import decimal

    card = lithic.own_card(limit_minor=200_000_000)
    with decimal.localcontext(prec=4):
        r, _ = buy(attach(KEY, lithic, policy=NO_POLICY), card, charge(lithic, 123_456_789, clear=123_456_789))
    assert r["amountSettled"] == {"amount": "1234567.89", "currency": "USD"}


def _lithic_error(kind, status=None):
    import httpx
    import lithic as sdk

    request = httpx.Request("POST", "https://sandbox.lithic.com/v1/cards")
    if kind == "APIConnectionError":
        return sdk.APIConnectionError(message="Connection error.", request=request)
    return getattr(sdk, kind)("Lithic said no", response=httpx.Response(present(status), request=request), body=None)


@pytest.mark.parametrize(
    "kind, status, code, says",
    [
        ("AuthenticationError", 401, "rail_not_configured", "Lithic refused the API key"),
        ("PermissionDeniedError", 403, "rail_not_configured", "Lithic refused the API key"),
        ("APIConnectionError", None, "rail_unavailable", "Lithic was unavailable; no card issued"),
        ("RateLimitError", 429, "rail_unavailable", "Lithic was unavailable; no card issued"),
        ("InternalServerError", 500, "rail_unavailable", "Lithic was unavailable; no card issued"),
        ("BadRequestError", 400, "validation_failed", "the card wasn't issued (BadRequestError)"),
    ],
)
def test_a_card_lithic_won_t_issue_says_why(lithic, kind, status, code, says):
    """Catches a refused key read as an outage or the other way round, the SDK's error class or code not named on
    the receipt, or the reason a developer reads changed. Lithic's own error classes."""
    lithic.fails_to_issue = _lithic_error(kind, status)  # as Lithic's SDK raises it: with no code of its own
    cards = attach(KEY, lithic, policy=NO_POLICY, issuing=True)
    with (
        pytest.raises(type(lithic.fails_to_issue)),
        payment(agent_name="a", idempotency_key="k", prev_hash=None) as p,
    ):
        cards.issue(Money("12.00", "USD"), merchant="Example Air")
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert (r["outcome"]["status"], r["outcome"]["stage"]) == ("failed", "validate")
    assert (r["outcome"]["error"]["code"], r["outcome"]["error"]["message"]) == (code, says)
    assert (r["railDetail"]["errorType"], r["railDetail"]["errorCode"]) == (kind, None)  # Lithic's SDK gives none


def test_the_last_decline_names_the_reason_and_the_charge():
    """Catches the charges read in the issuer's listing order (newest first) instead of when they were made, the
    reason left out of the message, or the declined charge not described. Both in the same second, as Lithic's
    whole-second times often have two: its newest-first order tells them apart (the older was named before)."""
    lithic = FakeLithic()
    lithic.at = datetime.now(UTC)  # one second for both charges
    card = lithic.own_card(limit_minor=2000)

    def twice(c):
        lithic.declines = ("DECLINED", ["CARD_SPEND_LIMIT_EXCEEDED"])
        charge(lithic, 500, merchant="First Air")(c)
        lithic.declines = ("DECLINED", ["SECURITY_VIOLATION"])
        charge(lithic, 600, merchant="Second Air")(c)

    r, _ = buy(attach(KEY, sdk(lithic), policy=NO_POLICY), card, twice)
    assert r["outcome"]["error"]["message"] == "declined by the issuer (SECURITY_VIOLATION)"
    x = r["railDetail"]
    assert (x["authorizations"], x["declineReason"], x["merchantName"], x["approved"]) == (
        2,
        "SECURITY_VIOLATION",
        "Second Air",
        False,
    )
    assert x["authorizationStatus"] == "DECLINED"


def test_an_open_authorization_waits_for_its_capture_window():
    """Catches the capture window counted back from now, or the time not in UTC."""
    from datetime import UTC, datetime, timedelta

    lithic = FakeLithic()
    card = lithic.own_card(limit_minor=2000)
    before = datetime.now(UTC)
    r, _ = buy(attach(KEY, sdk(lithic), policy=NO_POLICY), card, charge(lithic, 500))
    after = datetime.now(UTC)
    expires = datetime.fromisoformat(r["outcome"]["expiresAt"].replace("Z", "+00:00"))
    assert r["outcome"]["status"] == "pending"
    assert before + timedelta(days=7) - timedelta(seconds=1) <= expires <= after + timedelta(days=7)
    assert r["railDetail"]["authorizationStatus"] and r["railDetail"]["approved"] is True


def test_a_settled_purchase_names_every_authorization_and_capture():
    """Catches the capture ids, the captured total or the merchant's network id left out of railDetail, or an id of a
    long list cut or left out."""
    lithic = FakeLithic()
    card = lithic.own_card(limit_minor=0)

    def eight(c):
        for _ in range(8):  # 8 tokens of 36 characters: past what a single value may hold
            charge(lithic, 100, clear=100)(c)

    r, _ = buy(attach(KEY, sdk(lithic), policy=NO_POLICY), card, eight)
    x = r["railDetail"]
    ids = [t.token for t in sorted(lithic.txs.values(), key=lambda t: t.created)]
    captures = [e.token for t in sorted(lithic.txs.values(), key=lambda t: t.created) for e in t.events[1:]]
    assert r["amountSettled"] == {"amount": "8", "currency": "USD"} and x["capturedMinor"] == 800
    for listed, every in ((x["authorizationIds"], ids), (x["captureIds"], captures)):
        assert listed.split(",") == every
    assert x["merchantNetworkId"] == "ACQ-1"


def test_a_pending_purchase_of_many_charges_resolves(lithic):
    """Catches a purchase whose charges can't all be read again from its receipt, which would stay pending for good."""
    card = lithic.own_card(limit_minor=0)
    held, _ = buy(attach(KEY, lithic, policy=NO_POLICY), card, lambda c: [charge(lithic, 100)(c) for _ in range(8)])
    assert held["outcome"]["status"] == "pending"
    for token in list(lithic.txs):
        lithic.transactions.simulate_clearing(token=token)
    done = present(resolve(held, prev_hash=held["receiptHash"], signer=KEY, lithic_client=lithic)).to_dict()
    assert done["outcome"]["status"] == "settled" and done["amountSettled"] == {"amount": "8", "currency": "USD"}
    assert verify([held, done], [KEY.public_key()], checks=[CardChecks()]).ok


def test_every_page_of_a_card_s_charges_is_counted(lithic):
    """Catches a purchase counted from Lithic's first page of 100 charges."""
    with over_http(lithic) as client:
        r, _ = buy(
            attach(KEY, client, policy=NO_POLICY),
            lithic.own_card(limit_minor=0),
            lambda c: [charge(lithic, 100, clear=100)(c) for _ in range(120)],
        )
    assert r["railDetail"]["authorizations"] == 120
    assert r["amountSettled"] == {"amount": "120", "currency": "USD"}


def test_a_refund_long_after_its_purchase_is_found(lithic):
    """Catches a refund missed because the card made more than a page of transactions since."""
    bought = datetime.now(UTC)
    lithic.at = bought
    card = lithic.own_card(limit_minor=0)
    with over_http(lithic) as client:
        r, _ = buy(attach(KEY, client, policy=NO_POLICY), card, charge(lithic, 1000, clear=1000))
        lithic.at = bought + timedelta(seconds=1)
        lithic.transactions.simulate_return(amount=300, descriptor="Example Air", pan=card.pan)
        for _ in range(120):
            charge(lithic, 100, merchant="Elsewhere", clear=100)(card)
        found = money_back(r, receipts=[r], lithic_client=client)
    assert [(m.kind, present(m.amount)["amount"]) for m in found] == [("refund", "3")]


def test_a_capture_of_nothing_settles_nothing():
    """Catches a zero capture counted as a cent."""
    lithic = FakeLithic()
    r, _ = buy(attach(KEY, sdk(lithic), policy=NO_POLICY), lithic.own_card(), charge(lithic, 500, clear=0))
    assert r["amountSettled"] == {"amount": "0", "currency": "USD"} and r["railDetail"]["capturedMinor"] == 0


def test_a_charge_that_names_no_currency_is_counted_in_the_card_s():
    """Catches the card's currency not used when the issuer's charge names none."""
    lithic = FakeLithic()
    lithic.names_no_currency = True
    r, _ = buy(attach(KEY, sdk(lithic), policy=NO_POLICY), lithic.own_card(), charge(lithic, 500, clear=500))
    assert r["amountSettled"] == {"amount": "5", "currency": "USD"}


def test_an_authorization_released_uncaptured_moved_nothing():
    """Catches the reason a voided authorization failed lost."""
    lithic = FakeLithic()

    def void(c):
        t = lithic.transactions.simulate_authorization(amount=500, descriptor="Example Air", pan=c.pan)
        lithic.transactions.simulate_void(token=t.token)

    r, _ = buy(attach(KEY, sdk(lithic), policy=NO_POLICY), lithic.own_card(), void)
    o = r["outcome"]
    assert (o["status"], o["stage"], o["error"]["code"]) == ("failed", "settle", "counterparty_rejected")
    assert o["error"]["message"] == "authorization VOIDED, never captured"


@pytest.mark.parametrize("keep_open", [True, False])
def test_a_purchase_held_open_with_no_charge_yet_waits_its_capture_window(keep_open, slept):
    """Catches the window counted back, read in local time instead of UTC, or a purchase not held open read as
    waiting."""
    from datetime import UTC, datetime, timedelta

    lithic = FakeLithic()
    before = datetime.now(UTC)
    r, _ = buy(attach(KEY, sdk(lithic), policy=NO_POLICY), lithic.own_card(), lambda c: None, keep_open=keep_open)
    after = datetime.now(UTC)
    if not keep_open:
        assert r["outcome"]["status"] == "cancelled"
        return
    expires = datetime.fromisoformat(r["outcome"]["expiresAt"].replace("Z", "+00:00"))
    assert r["outcome"]["status"] == "pending" and before + timedelta(days=7) - timedelta(seconds=1) <= expires
    assert expires <= after + timedelta(days=7)


def test_an_error_without_a_code_names_no_code():
    """Catches an error that carries no code read as if it did (or failing on it)."""
    lithic = FakeLithic()
    lithic.fails_to_issue = ValueError("no such program")
    with (
        pytest.raises(ValueError, match="no such program"),
        payment(agent_name="a", idempotency_key="k", prev_hash=None) as p,
    ):
        attach(KEY, sdk(lithic), policy=NO_POLICY, issuing=True).issue(Money("12.00", "USD"), merchant="Example Air")
    assert p.receipt is not None
    r = p.receipt.to_dict()
    assert r["outcome"]["error"]["message"] == "the card wasn't issued (ValueError)"
    assert (r["railDetail"]["errorType"], r["railDetail"].get("errorCode")) == ("ValueError", None)


def test_a_card_whose_charges_can_t_be_read_isn_t_used():
    """Catches a purchase on a reused card going ahead when its earlier charges can't be told apart, or its receipt
    not saying nothing was issued."""
    lithic = FakeLithic()
    card = lithic.own_card(limit_minor=0)
    lithic.fails_to_list = _lithic_error("APIConnectionError")
    with (
        pytest.raises(RuntimeError, match="couldn't read card"),
        payment(agent_name="a", idempotency_key="k", prev_hash=None) as p,
    ):
        attach(KEY, sdk(lithic), policy=NO_POLICY, issuing=True).use(
            card.token, Money("7.00", "USD"), merchant="Example Air"
        )
    assert p.receipt is not None
    o = p.receipt.to_dict()["outcome"]
    assert (o["status"], o["stage"], o["error"]["code"], o["error"]["message"]) == (
        "failed",
        "validate",
        "validation_failed",
        "no card was issued",
    )


def test_a_card_whose_earlier_charges_can_t_be_read_isn_t_handed_over():
    """The same for a card the agent issued itself (paying_with). Catches it handed over all the same: a charge from
    before the block would then count as this purchase's."""
    lithic = FakeLithic()
    card, handed = lithic.own_card(), []
    lithic.fails_to_list = _lithic_error("APIConnectionError")
    with (
        payment(agent_name="a", idempotency_key="k", prev_hash=None) as p,
        pytest.raises(RuntimeError, match="couldn't read card"),
    ):
        handed.append(attach(KEY, sdk(lithic), policy=NO_POLICY).paying_with(card.token, merchant="Example Air"))
    assert handed == [] and p.receipt is None


def test_a_charge_that_can_t_be_read_leaves_the_purchase_open():
    """Lithic can't be read when the block ends, or when it's resolved: the card was charged, so the purchase stays
    pending until it can be. Catches it recorded as cancelled, as if nobody had charged the card."""
    lithic = FakeLithic()
    card = lithic.own_card()

    def charged_as_lithic_goes_down(c):
        charge(lithic, 500, clear=500)(c)
        lithic.fails_to_list = _lithic_error("APIConnectionError")

    r, _ = buy(attach(KEY, sdk(lithic), policy=NO_POLICY), card, charged_as_lithic_goes_down)
    assert r["outcome"]["status"] == "pending" and r["outcome"]["pendingReason"] == "counterparty"
    assert resolve(r, prev_hash=r["receiptHash"], signer=KEY, lithic_client=sdk(lithic)) is None  # still down
    lithic.fails_to_list = None
    done = present(resolve(r, prev_hash=r["receiptHash"], signer=KEY, lithic_client=sdk(lithic))).to_dict()
    assert done["outcome"]["status"] == "settled" and done["amountSettled"] == {"amount": "5", "currency": "USD"}


def test_an_earlier_purchase_s_refund_isn_t_this_one_s_charge(lithic, slept):
    """A refund lands on the card while a purchase is open, and nobody charges it. Catches the refund counted as the
    purchase's charge: settled, for money that came back."""

    def refunded(c):
        lithic.transactions.simulate_return(amount=500, descriptor="Example Air", pan=c.pan)

    r, _ = buy(attach(KEY, lithic, policy=NO_POLICY), lithic.own_card(), refunded)
    assert r["outcome"]["status"] == "cancelled" and r["amountSettled"] is None


def test_a_card_is_issued_on_the_account_you_name(lithic, slept):
    """Catches account= dropped, so that the card spends from the program's own account."""
    account = "b68b7424-aa69-4cbc-a946-30d90181b621"
    cards = attach(KEY, lithic, policy=NO_POLICY, issuing=True, account=account)
    with payment(agent_name="a", idempotency_key="k", prev_hash=None):
        issued = cards.issue(Money("12.00", "USD"), merchant="Example Air")
    assert lithic.cards_[issued.id].account_token == account


@pytest.mark.parametrize(
    "currency, amount",
    [("JPY", "500"), ("KWD", "0.5"), ("USD", "5"), ("USDC", "500")],
    ids=["no-minor-unit", "three-decimals", "two-decimals", "not-iso: kept as given"],
)
def test_a_charge_is_counted_in_its_currency_s_minor_units(currency, amount):
    """Catches a currency's minor units misread: yen have none, dinars three, and a code that isn't ISO 4217 (three
    letters) is kept as the issuer gave it."""
    lithic = FakeLithic()
    lithic.currency = currency
    r, _ = buy(attach(KEY, sdk(lithic), policy=NO_POLICY), lithic.own_card(), charge(lithic, 500, clear=500))
    assert r["amountSettled"] == {"amount": amount, "currency": currency}


def test_a_cancelled_purchase_s_error_names_its_status_alone(slept):
    """Catches raise_for_status giving a receipt with no error code an empty or stray one."""
    from linkhash.provo import PaymentNotSettled

    lithic = FakeLithic()
    card = lithic.own_card()
    with payment(agent_name="trip-agent", idempotency_key="k1", prev_hash=None) as p:
        attach(KEY, sdk(lithic), policy=NO_POLICY).paying_with(
            card.token, merchant="Example Air"
        )  # and the merchant charges nothing
    assert p.receipt is not None
    assert p.receipt.status == "cancelled"
    with pytest.raises(PaymentNotSettled) as e:
        p.raise_for_status()
    assert str(e.value) == f"receipt {p.receipt.receipt_id}: cancelled"
